import errno
import threading
from types import SimpleNamespace

import pytest

from quartermaster.alerts import drive_watch, tones
from tests.fakes import Clock
from tests.test_drive_watch import Child, FLIPPER_BLE, META_BLE, Player, watch, wifi


def player_rig(tmp_path, monkeypatch, *, cardputer=False, popen=None, gain=None):
    monkeypatch.setattr(tones, "find_player", lambda: "/usr/bin/aplay")
    clock, started = Clock(), []

    def launch(argv, **kwargs):
        child = Child(argv)
        started.append(child)
        return popen(child) if popen is not None else child

    player = tones.Player(tmp_path, launch, clock, cardputer=cardputer, gain=gain)
    # These tests advance time and drive one worker step themselves.
    player._thread = SimpleNamespace(join=lambda **kwargs: None, is_alive=lambda: False)
    return player, clock, started


@pytest.mark.parametrize("cardputer", [False, True])
def test_a_busy_speaker_retries_the_original_selected_tone_without_another_detection(tmp_path, monkeypatch, cardputer):
    player, clock, started = player_rig(tmp_path, monkeypatch, cardputer=cardputer)
    assert player.play("owl", "low", kind="flock") and player.step() == "flock"
    started[0].code = 1
    assert player.step() is None
    clock.advance(tones.RETRY_SECONDS[0])
    assert player.step() == "flock"
    assert started[1].argv == started[0].argv
    started[1].code = 0
    assert player.step() is None and player.failures == 0 and not player.queue.pending


def test_pipewire_failure_replays_the_same_tone_through_aplay(tmp_path, monkeypatch):
    player, clock, started = player_rig(tmp_path, monkeypatch, cardputer=True,
                                         gain=lambda: ("/usr/bin/pw-play", 2.0))
    assert player.play("wrist", "medium", kind="glasses") and player.step() == "glasses"
    assert started[0].argv[0] == "/usr/bin/pw-play"
    started[0].code = 1
    player.step()
    clock.advance(tones.RETRY_SECONDS[0])
    assert player.step() == "glasses"
    assert started[1].argv[:2] == ["/usr/bin/aplay", "-q"]
    assert started[1].argv[-1].endswith("wrist-medium-plain.wav")


@pytest.mark.parametrize("number", [errno.EAGAIN, errno.ENOMEM, errno.EMFILE, errno.ENFILE])
def test_transient_launch_failure_keeps_the_request(tmp_path, monkeypatch, number):
    def launch(child):
        if len(started) == 1:
            raise OSError(number, "temporary launch failure")
        return child

    player, clock, started = player_rig(tmp_path, monkeypatch, popen=launch)
    assert player.play("chirp", "medium", kind="flock") and player.step() is None
    clock.advance(tones.RETRY_SECONDS[0])
    assert player.step() == "flock" and started[1].argv == started[0].argv


def test_missing_pipewire_player_falls_back_without_losing_the_alert(tmp_path, monkeypatch):
    def launch(child):
        if child.argv[0] == "/usr/bin/pw-play":
            raise OSError(errno.ENOENT, "pw-play removed")
        return child

    player, clock, started = player_rig(tmp_path, monkeypatch, popen=launch, cardputer=True,
                                         gain=lambda: ("/usr/bin/pw-play", 2.0))
    assert player.play("caw", kind="flock") and player.step() is None
    clock.advance(tones.RETRY_SECONDS[0])
    assert player.step() == "flock" and not player.failed
    assert started[-1].argv[0] == "/usr/bin/aplay"


def test_failed_tones_expire_instead_of_sounding_long_after_a_pass(tmp_path, monkeypatch):
    player, clock, started = player_rig(tmp_path, monkeypatch)
    assert player.play("caw", kind="flock") and player.step() == "flock"
    started[0].code = 1
    player.step()
    clock.advance(tones.EXPIRE_SECONDS + 1)
    assert player.step() is None and len(started) == 1 and not player.queue.pending


@pytest.mark.parametrize("cancel", ["hush", "stop", "kind"])
def test_cancellation_during_synthesis_never_launches_the_tone(tmp_path, monkeypatch, cancel):
    player, _, started = player_rig(tmp_path, monkeypatch)

    def synthesize(*args, **kwargs):
        if cancel == "kind":
            player.cancel({"flock"})
        else:
            getattr(player, cancel)()
        return tmp_path / "tone.wav"

    monkeypatch.setattr(player, "path", synthesize)
    assert player.play("caw", kind="flock")
    assert player.step() is None and not started and not player.queue.pending


def test_a_stuck_player_releases_the_speaker_for_a_fresh_alert(tmp_path, monkeypatch):
    player, clock, started = player_rig(tmp_path, monkeypatch)
    assert player.play("caw", kind="flock") and player.step() == "flock"
    clock.advance(tones.PLAY_TIMEOUT - 1)
    assert player.play("ping", kind="glasses")
    clock.advance(1)
    assert player.step() is None and started[0].ended
    clock.advance(tones.RETRY_SECONDS[0])
    assert player.step() == "glasses"


def test_a_player_that_ignores_termination_is_killed_and_reaped(tmp_path, monkeypatch):
    player, clock, started = player_rig(tmp_path, monkeypatch)
    assert player.play("caw", kind="flock") and player.step() == "flock"
    child = started[0]
    cleanup = []

    def wait(timeout):
        assert timeout == tones.END_TIMEOUT
        cleanup.append("wait")
        if child.code is None:
            raise tones.subprocess.TimeoutExpired("aplay", timeout)
        return child.code

    def kill():
        cleanup.append("kill")
        child.code = -9

    child.terminate = lambda: cleanup.append("terminate")
    child.wait, child.kill = wait, kill
    clock.advance(tones.PLAY_TIMEOUT)
    player.step()
    assert cleanup == ["terminate", "wait", "kill", "wait"] and child.code == -9


def test_play_is_rejected_while_a_previous_worker_is_still_stopping(tmp_path, monkeypatch):
    player, _, started = player_rig(tmp_path, monkeypatch)
    player._thread.is_alive = lambda: True
    player.stop()
    assert not player.play("caw", kind="flock") and not player.queue.pending and not started


def test_worker_notices_a_failed_player_even_when_no_new_alert_arrives(tmp_path, monkeypatch):
    monkeypatch.setattr(tones, "find_player", lambda: "/usr/bin/aplay")
    monkeypatch.setattr(tones, "RETRY_SECONDS", (0.01, 0.02, 0.05))
    retried, started = threading.Event(), []

    def launch(argv, **kwargs):
        child = Child(argv)
        started.append(child)
        child.code = 1 if len(started) == 1 else 0
        if len(started) == 2:
            retried.set()
        return child

    player = tones.Player(tmp_path, launch)
    try:
        assert player.play("caw", kind="flock")
        assert retried.wait(2), "the active child must be polled without a new queue request"
        assert started[0].argv == started[1].argv
    finally:
        player.stop()


def two_kinds(tmp_path):
    clock = Clock()
    watched = watch(tmp_path, clock, drive_alert_pacing="calm", drive_alert_sounds={"flock": "owl", "glasses": "wrist"})
    watched.offer_wifi([wifi("B4:1E:52:00:00:01")])
    watched.offer_ble(META_BLE)
    watched.drain()
    assert watched.player.calls == [("owl", "flock")]
    return watched, clock


def test_a_second_alert_kind_gets_its_selected_tone_after_shared_spacing(tmp_path):
    watched, clock = two_kinds(tmp_path)
    clock.advance(drive_watch.TONE_SPACING)
    watched.drain()       # no second detection is needed
    assert watched.player.calls == [("owl", "flock"), ("wrist", "glasses")]
    assert next(a for a in watched.alert_list() if a["category"] == "glasses")["tone"]
    watched.drain()
    assert len(watched.player.calls) == 2


def test_drive_worker_dispatches_a_waiting_kind_without_another_scan(tmp_path, monkeypatch):
    import time

    heard = threading.Event()

    class Speaker(Player):
        def play(self, tone, volume="high", kind=None, priority=50, preview=False, *, distinct=False, event=None):
            result = super().play(tone, volume, kind, priority, preview)
            if kind == "glasses":
                heard.set()
            return result

    monkeypatch.setattr(drive_watch, "TONE_SPACING", 0.04)
    watched = watch(tmp_path, time.monotonic, player=Speaker(), drive_alert_pacing="calm")
    watched.threads = True
    watched.start(watched.clock())
    watched.started -= drive_watch.START_SILENCE
    try:
        watched.offer_wifi([wifi("B4:1E:52:00:00:01")])
        watched.offer_ble(META_BLE)
        assert heard.wait(2), "the Drive Alerts worker must wake for a deferred tone without another scan"
        assert watched.player.calls == [("caw", "flock"), ("ping", "glasses")]
    finally:
        watched.stop()


def test_canceling_a_drive_kind_leaves_an_unrelated_preview_alone(tmp_path, monkeypatch):
    player, clock, started = player_rig(tmp_path, monkeypatch)
    assert player.play("caw", kind="flock") and player.step() == "flock"
    assert player.play("wrist", preview=True)
    player.cancel({"flock", "glasses"})
    assert started[0].ended
    assert player.step() == "preview" and started[1].argv[-1].endswith("wrist-high.wav")
    clock.advance(tones.REPEAT_SECONDS)
    started[1].code = 0
    assert player.step() is None and len(started) == 2


@pytest.mark.parametrize("setting", [{"drive_alert_mute": ["glasses"]}, {"drive_alert_tones": False},
                                     {"drive_alert_volume": "off"}, {"drive_alert_types": ["flock"]},
                                     {"drive_alert_sounds": {"glasses": "silent"}}])
def test_deferred_tones_respect_settings_changed_while_waiting(tmp_path, setting):
    watched, clock = two_kinds(tmp_path)
    watched.configure({"drive_alert_pacing": "calm", "drive_alert_sounds": {"flock": "owl", "glasses": "wrist"}, **setting})
    clock.advance(drive_watch.TONE_SPACING)
    watched.drain()
    assert watched.player.calls == [("owl", "flock")]


def test_silencing_a_device_cancels_its_waiting_tone(tmp_path):
    watched, clock = two_kinds(tmp_path)
    shown = next(a for a in watched.alert_list() if a["category"] == "glasses")
    assert watched.silence(shown)
    clock.advance(drive_watch.TONE_SPACING)
    watched.drain()
    assert watched.player.calls == [("owl", "flock")]


@pytest.mark.parametrize("setting", ["drive_alert_skip", "ignore"])
@pytest.mark.parametrize("entry", [META_BLE["address"], "Ray-Ban Meta"])
def test_a_waiting_alert_rechecks_new_device_skip_and_ignore_entries(tmp_path, setting, entry):
    clock = Clock()
    watched = watch(tmp_path, clock, drive_alert_pacing="calm")
    watched.offer_wifi([wifi("B4:1E:52:00:00:01")])
    watched.offer_ble(dict(META_BLE, name="Ray-Ban Meta"))
    watched.drain()
    assert watched.player.calls == [("caw", "flock")]
    watched.configure({"drive_alert_pacing": "calm", setting: [entry]})
    clock.advance(drive_watch.TONE_SPACING)
    watched.drain()
    assert watched.player.calls == [("caw", "flock")]


def test_a_flood_muted_kind_cannot_sound_a_previously_deferred_tone(tmp_path):
    clock = Clock()
    watched = watch(tmp_path, clock, drive_alert_pacing="calm", drive_alert_types=["flock", "hacker"], drive_alert_min="low")
    watched.offer_wifi([wifi("B4:1E:52:00:00:01")])
    for i in range(drive_watch.FLOOD_COUNT + 1):
        watched.offer_ble(dict(FLIPPER_BLE, address="80:E1:26:44:56:%02X" % i, address_type=0))
    watched.drain()
    assert any(a.get("flood") for a in watched.alert_list())
    clock.advance(drive_watch.TONE_SPACING)
    watched.drain()
    assert watched.player.calls == [("caw", "flock")]


@pytest.mark.parametrize("setting,expected", [("ignore", [("blip", "mine")]), ("drive_alert_skip", [])])
def test_my_alert_still_overrides_ignore_but_never_device_silence(tmp_path, setting, expected):
    watched = watch(tmp_path, drive_watch=["Patrol"], **{setting: ["Patrol"]})
    watched.offer_wifi([wifi("00:11:22:33:44:55", "Patrol")])
    watched.drain()
    assert watched.player.calls == expected


@pytest.mark.parametrize("action", ["quiet", "stop"])
def test_quiet_or_stopping_the_drive_cancels_deferred_tones(tmp_path, action):
    watched, clock = two_kinds(tmp_path)
    getattr(watched, action)()
    clock.advance(drive_watch.TONE_SPACING)
    watched.drain()
    assert watched.player.calls == [("owl", "flock")]


def test_a_deferred_alert_cannot_become_stale_audio(tmp_path):
    watched, clock = two_kinds(tmp_path)
    clock.advance(drive_watch.TONE_WAIT_SECONDS + 1)
    watched.drain()
    assert watched.player.calls == [("owl", "flock")]


def test_stopping_worker_cannot_forget_the_worker_that_started_after_it(tmp_path, monkeypatch):
    monkeypatch.setattr(tones, "find_player", lambda: "/usr/bin/aplay")
    player = tones.Player(tmp_path, lambda argv, **kwargs: Child(argv))
    monkeypatch.setattr(player, "path", lambda *args, **kwargs: tmp_path / "preview.wav")
    assert player.play("ping", preview=True)
    first = player._thread
    join_first = first.join
    successors = []

    def restart_after_exit(timeout):
        join_first(timeout)
        assert not first.is_alive()
        assert player.play("blip", preview=True)
        successors.append(player._thread)

    monkeypatch.setattr(first, "join", restart_after_exit)
    try:
        player.stop()
        assert player._thread is successors[0]
        assert player.play("ping", preview=True) and player._thread is successors[0]
    finally:
        player.stop()
        for thread in successors:
            thread.join(2)
            assert not thread.is_alive()


@pytest.mark.parametrize("number", [errno.ENOSPC, errno.EDQUOT])
def test_tone_cache_retries_after_space_becomes_available(tmp_path, monkeypatch, number):
    player, clock, started = player_rig(tmp_path, monkeypatch)
    replace = tones.os.replace
    attempts = []

    def save(source, destination):
        attempts.append(destination.name)
        if len(attempts) == 1:
            raise OSError(number, "tone cache is full")
        return replace(source, destination)

    monkeypatch.setattr(tones.os, "replace", save)
    assert player.play("ping", "medium", preview=True) and player.step() is None
    assert player.available() and not started
    assert player.step() is None and len(attempts) == 1
    clock.advance(tones.RETRY_SECONDS[0])
    assert player.step() == "preview"
    assert attempts == ["ping-medium.wav"] * 2 and len(started) == 1
    assert started[0].argv[-1].endswith("ping-medium.wav")


def test_quiet_and_new_requests_keep_working_while_a_stubborn_player_exits(tmp_path, monkeypatch):
    player, _, children = player_rig(tmp_path, monkeypatch)
    assert player.play("ping", preview=True) and player.step() == "preview"
    child = children[0]
    child.terminate = lambda: None
    reaped = []

    def wait(timeout):
        # Submitting another preview here proves neither the UI nor the queue lock waits on the sound process.
        assert threading.current_thread() is not threading.main_thread()
        assert not player._lock.locked()
        assert len(children) == 1 and player.play("blip", preview=True)
        child.code = -15
        reaped.append(True)

    child.wait = wait
    player.hush()
    assert not reaped and player._child is None
    worker = threading.Thread(target=player.step)
    worker.start()
    worker.join(2)
    assert not worker.is_alive() and reaped and len(children) == 2
    assert children[-1].argv[-1].endswith("blip-high.wav")


def test_a_killed_player_must_exit_before_another_starts(tmp_path, monkeypatch):
    player, _, children = player_rig(tmp_path, monkeypatch)
    assert player.play("ping", preview=True) and player.step() == "preview"
    child = children[0]
    child.terminate = child.kill = lambda: None

    def wait(timeout):
        if child.code is None:
            raise tones.subprocess.TimeoutExpired(child.argv, timeout)
        return child.code

    child.wait = wait
    player.hush()
    assert player.play("blip", preview=True)
    assert player.step() is None and len(children) == 1
    child.code = -9
    assert player.step() == "preview" and len(children) == 2
