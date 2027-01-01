"""Popular visits: 2.4 and 5 GHz every sweep, 6 GHz spread out, and returns to the channels paying off now."""

from quartermaster.radio import popular_visits
from quartermaster.radio.popular_visits import FULL_SECONDS, Scheduler, Yield, preferred_6ghz

LOW = tuple(2407 + 5 * channel for channel in range(1, 12)) + tuple(5000 + 5 * c for c in range(36, 65, 4))
SIX = tuple(5950 + 5 * channel for channel in range(1, 234, 4))


class Clock:
    now = 100.0

    def __call__(self):
        return self.now


def schedule(permitted=LOW + SIX, **options):
    clock = Clock()
    live = Yield(clock=clock)
    return clock, live, Scheduler(permitted, live, **dict({"enabled": True, "clock": clock}, **options))


def sweep(clock, plan, seconds=1.0):
    values, kind = plan.next()
    clock.now += seconds
    assert plan.succeeded(kind, values)
    return set(values), kind


def test_there_are_fifteen_preferred_channels_in_the_band():
    assert sum(map(preferred_6ghz, SIX)) == 15 and not any(map(preferred_6ghz, LOW))


def test_first_sweep_is_full_then_every_low_channel_returns_with_a_third_of_the_preferred_ones():
    clock, _, plan = schedule()
    assert sweep(clock, plan) == (set(LOW + SIX), "full")
    spread = []
    for _ in range(3):
        values, kind = sweep(clock, plan)
        assert kind == "priority" and set(LOW) < values
        spread.append(values - set(LOW))
    assert [len(part) for part in spread] == [5, 5, 5]
    assert set.union(*spread) == set(filter(preferred_6ghz, SIX))


def test_the_full_sweep_returns_sooner_to_a_smaller_share():
    def wait(size):
        return schedule((LOW + SIX)[:size])[2].full_seconds

    whole = LOW + tuple(range(5500, 5721, 20)) + tuple(range(5745, 5886, 20)) + SIX
    assert schedule(whole)[2].full_seconds == FULL_SECONDS
    assert 4 < wait(49) < 6 and wait(17) < 1 and wait(17) < wait(33) < wait(49)


def test_a_small_share_gets_no_bonus_visits():
    clock, live, plan = schedule(LOW[:12] + SIX[:4])
    live.found({LOW[0]: 50})
    for _ in range(6):
        values, _ = sweep(clock, plan, .2)
        assert set(LOW[:12]) <= values


def test_disabled_or_six_ghz_only_shares_keep_full_sweeps():
    for permitted, enabled in ((LOW + SIX, False), (SIX, True)):
        clock, live, plan = schedule(permitted, enabled=enabled)
        live.found({permitted[0]: 50})
        assert all(sweep(clock, plan) == (set(permitted), "full") for _ in range(4))


def test_full_sweep_returns_on_its_timer_and_a_failed_one_stays_due():
    clock, _, plan = schedule()
    sweep(clock, plan)
    clock.now += plan.full_seconds + .01
    assert plan.next()[1] == "full"
    clock.now = 101.0
    assert plan.next()[1] == "full"


def test_bonus_goes_to_the_best_channels_alternates_with_quick_sweeps_and_fades():
    clock, live, plan = schedule()
    sweep(clock, plan)
    live.found({2437: 20, 5180: 10, 9999999: 5})
    assert sweep(clock, plan, .3)[0] == {2437, 5180}
    assert set(LOW) < sweep(clock, plan)[0]
    assert sweep(clock, plan, .3)[0] == {2437, 5180}
    clock.now += 1000
    assert live.best(LOW) == ()


def test_bonus_never_leaves_the_share_or_grows_past_its_limits():
    _, live, _ = schedule()
    live.found({frequency: 9 for frequency in LOW + SIX})
    assert len(live.best(LOW + SIX)) == popular_visits.BONUS_MOST
    assert live.best((2412, 2437, 2462)) == (2412,)
    assert live.best((5500,)) == ()


def test_channels_learned_from_saved_drives_start_the_bonus_until_this_drive_has_its_own():
    clock, live, plan = schedule(learned=(2412, 5180, 5975))
    sweep(clock, plan)
    assert sweep(clock, plan)[0] == {2412, 5180}
    live.found({2462: 3})
    sweep(clock, plan)
    assert sweep(clock, plan)[0] == {2462}


def test_a_changed_share_starts_again_with_a_full_sweep():
    clock, _, plan = schedule()
    sweep(clock, plan)
    plan.update(LOW, True)
    assert sweep(clock, plan) == (set(LOW), "full")


def test_a_result_that_was_not_asked_for_changes_nothing():
    clock, _, plan = schedule()
    values, kind = plan.next()
    assert not plan.succeeded("priority", values) and not plan.succeeded(kind, values[1:])
    assert plan.last_full is None and plan.succeeded(kind, values) and not plan.succeeded(kind, values)


def test_telling_ignores_the_built_in_radio_and_survives_a_failure():
    class Broken:
        def discovered(self, *_):
            raise RuntimeError("no")

    calls = []

    class Book:
        def discovered(self, *values):
            calls.append(values)

    popular_visits.tell(Broken(), {"external": True, "interface": "wlan1"}, {2412: 1})
    popular_visits.tell(Book(), {"external": False, "interface": "wlan0"}, {2412: 1})
    popular_visits.tell(Book(), {"external": True, "interface": "wlan1"}, {})
    popular_visits.tell(None, {"external": True}, {2412: 1})
    popular_visits.tell(Book(), {"external": True, "interface": "wlan1"}, {2412: 2})
    assert calls == [("wlan1", {2412: 2})]
