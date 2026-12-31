"""Known Blog V4 compatibility is checked without opening real radios or speakers."""

import signal
import time

import pytest

from quartermaster.sdr import check, listen, runner
from quartermaster.system import sticks
from tests.test_listen import OPENED, Tools, posix, session, start, want
from tests.test_listen_screen import listen_app, open_listen, playing
from tests.test_ui import press, wait_for

pytestmark = pytest.mark.usefixtures("no_stray_radios")
OLD_DRIVER = OPENED.replace(check.V4_SEEN + "\n", "")
V4L_OPENED = OPENED.replace("Blog V4,", "Blog V4L,").replace(check.V4_SEEN, check.V4L_SEEN)
GENERIC_OPENED = OLD_DRIVER.replace("RTLSDRBlog, Blog V4", "Realtek, RTL2838UHIDIR")


@pytest.mark.parametrize("marker,field", [(check.V4_SEEN, "v4"), (check.V4L_SEEN, "v4l")])
def test_v4_announcement_survives_split_reads_and_bounded_stderr_history(tmp_path, marker, field):
    path = tmp_path / "listen.err"
    path.write_text(marker[:-9])
    ear = listen.Ear(path)
    ear.read()
    assert not getattr(ear, field)
    with path.open("a") as handle:
        handle.write(marker[-9:] + "\n")
    ear.read()
    assert getattr(ear, field)
    with path.open("a") as handle:
        handle.write("unrelated diagnostic\n" * 1000)
    ear.read()
    assert getattr(ear, field) and marker not in ear.text


@pytest.mark.parametrize("marker,field", [(check.V4_SEEN, "v4"), (check.V4L_SEEN, "v4l")])
def test_first_diagnostic_chunk_keeps_proof_before_trimming_history(tmp_path, marker, field):
    path = tmp_path / "listen.err"
    path.write_text(OLD_DRIVER + marker + "\n" + "diagnostic line\n" * 1500)
    ear = listen.Ear(path)
    ear.read()
    assert getattr(ear, field) and ear.serial == "00000001"
    assert len(ear.text) == 16384 and marker not in ear.text


@posix
@pytest.mark.parametrize("variant,said,error", [("v4", OLD_DRIVER, listen.V4_DRIVER),
                                               ("v4l", OLD_DRIVER, listen.V4L_DRIVER),
                                               ("v4l", OPENED, listen.V4L_DRIVER),
                                               ("v4", V4L_OPENED, listen.V4_DRIVER)])
def test_known_v4_without_driver_support_cannot_play_or_record_static(tmp_path, variant, said, error):
    tools = Tools(said=said)
    made = session(tmp_path, wanted=want(98100000, listen.WFM), serial="00000001", **{variant: True})
    made.record(True)
    stick, made, job = start(tmp_path, tools, made)
    try:
        wait_for(lambda: job.over)
        assert job.state == runner.FAILED and job.error == error
        assert tools.sinks == [] and not listen.recordings(tmp_path / "listen")
        assert made.view.state == listen.TUNING and stick.holder == ""
        assert tools.radios[0].signals == [signal.SIGTERM]
    finally:
        stick.close()
        tools.close()


@posix
@pytest.mark.parametrize("variant,said", [("v4", OPENED), ("v4l", V4L_OPENED), ("", GENERIC_OPENED)])
def test_supported_v4_and_generic_receivers_still_play(tmp_path, variant, said):
    tools = Tools(said=said)
    made = session(tmp_path, wanted=want(98100000, listen.WFM), serial="00000001",
                   **({variant: True} if variant else {}))
    stick, made, job = start(tmp_path, tools, made)
    try:
        wait_for(lambda: made.view.state == listen.PLAYING and tools.sinks)
        assert tools.started[0][-3:] == ["-M", "wbfm", "-"]
        assert "--rate=32000" in tools.started[1]
        stick.stop()
        wait_for(lambda: job.over)
        assert job.error == "" and stick.holder == ""
    finally:
        stick.close()
        tools.close()


@posix
@pytest.mark.parametrize("variant,marker", [("v4", check.V4_SEEN), ("v4l", check.V4L_SEEN)])
def test_v4_announcement_can_arrive_after_pcm_without_premature_error(tmp_path, variant, marker):
    tools = Tools(said=OLD_DRIVER + marker[:-9])
    made = session(tmp_path, serial="00000001", **{variant: True})
    made.start_wait = 2.0
    stick, made, job = start(tmp_path, tools, made)
    try:
        wait_for(lambda: tools.radios)
        time.sleep(0.15)
        assert not job.over and made.view.state == listen.TUNING and tools.sinks == []
        with (tmp_path / "run" / "listen.err").open("ab") as handle:
            handle.write((marker[-9:] + "\n").encode())
        wait_for(lambda: made.view.state == listen.PLAYING and tools.sinks)
        stick.stop()
        wait_for(lambda: job.over)
        assert job.error == ""
    finally:
        stick.close()
        tools.close()


@posix
def test_stop_during_v4_check_releases_receiver_without_false_error(tmp_path):
    tools = Tools(said=OLD_DRIVER)
    made = session(tmp_path, v4=True)
    made.start_wait = 5.0
    stick, made, job = start(tmp_path, tools, made)
    try:
        wait_for(lambda: tools.radios)
        stick.stop()
        wait_for(lambda: job.over)
        assert job.state == runner.STOPPED and job.error == "" and stick.holder == ""
        assert not tools.sinks and tools.radios[0].signals == [signal.SIGTERM]
    finally:
        stick.close()
        tools.close()


@posix
def test_each_retune_checks_its_own_driver_startup(tmp_path):
    tools = Tools()
    made = session(tmp_path, v4=True)
    stick, made, job = start(tmp_path, tools, made)
    try:
        wait_for(lambda: made.view.state == listen.PLAYING and tools.sinks)
        tools.said = OLD_DRIVER
        made.tune(want(98100000, listen.WFM))
        wait_for(lambda: job.over)
        assert len(tools.radios) == 2 and len(tools.sinks) == 1
        assert job.error == listen.V4_DRIVER and stick.holder == ""
        assert all(radio.signals == [signal.SIGTERM] for radio in tools.radios)
    finally:
        stick.close()
        tools.close()


@posix
def test_other_selected_serial_keeps_existing_warning_instead_of_v4_error(tmp_path):
    tools = Tools(said=OLD_DRIVER.replace("00000001", "00000002").replace("RTLSDRBlog, Blog V4", "Realtek, RTL2838UHIDIR"))
    made = session(tmp_path, v4=True, serial="00000001")
    stick, made, job = start(tmp_path, tools, made)
    try:
        wait_for(lambda: made.view.state == listen.PLAYING and tools.sinks)
        assert made.view.note == listen.OTHER_STICK
        stick.stop()
        wait_for(lambda: job.over)
        assert job.error == ""
    finally:
        stick.close()
        tools.close()


@posix
@pytest.mark.parametrize("product,error", [("Blog V4", listen.V4_DRIVER), ("Blog V4L", listen.V4L_DRIVER)])
def test_other_selected_v4_family_receiver_still_requires_its_driver(tmp_path, product, error):
    said = OLD_DRIVER.replace("00000001", "00000002").replace("Blog V4,", product + ",")
    tools = Tools(said=said)
    made = session(tmp_path, v4l=True, serial="00000001")
    stick, made, job = start(tmp_path, tools, made)
    try:
        wait_for(lambda: job.over)
        assert job.error == error and tools.sinks == []
    finally:
        stick.close()
        tools.close()


@posix
@pytest.mark.parametrize("model", ["Blog V4", "Blog V4L", "Blog V3"])
def test_listen_screen_passes_only_known_usb_v4_identity(tmp_path, monkeypatch, model):
    app = listen_app(tmp_path, tools=Tools(said=V4L_OPENED if model == "Blog V4L" else OPENED))
    port = app.hw.sdr[0]["port"]
    known = sticks.Stick(port, "0bda:2838", "RTLSDRBlog", model, "00000001", "")
    monkeypatch.setattr(sticks, "found", lambda: {port: known})
    screen = open_listen(app)
    try:
        playing(app, screen)
        assert screen.session.v4 is (model == "Blog V4")
        assert screen.session.v4l is (model == "Blog V4L")
        press(app, "ESC")
        wait_for(lambda: screen.job.over and app.sticks.holder == "")
        assert screen.gone and all(radio.returncode == 0 for radio in app.radio.radios)
    finally:
        app.shutdown()


def test_v4_lite_usb_identity_is_distinct_and_not_inferred_from_generic_names():
    lite = sticks.Stick("1-1", "0bda:2838", "RTLSDRBlog", "Blog V4L", "1", "")
    assert sticks.v4l(lite) and not sticks.v4(lite)
    assert sticks.model(lite) == "RTL-SDR Blog V4L (Lite)"
    assert not sticks.v4l(lite._replace(maker="Generic"))
    assert not sticks.v4l(lite._replace(product="Blog V4"))
    assert not sticks.v4l(None)


@pytest.mark.parametrize("marker,good", [(check.V4L_SEEN, True), (check.V4_SEEN, False), ("", False)])
def test_stick_check_requires_v4_lite_driver_announcement(marker, good):
    result = check.parse("Reading samples in async mode...", OLD_DRIVER + marker)
    level, message = check.verdict(result, 5, v4l=True, serial="00000001")
    assert result.v4l is good
    if good:
        assert level == check.OK
    else:
        assert (level, message) == (check.BAD, check.V4L_DRIVER)


def test_v4_lite_check_preserves_wrong_receiver_warning_and_real_open_error():
    result = check.parse("Reading samples in async mode...", OLD_DRIVER.replace("00000001", "2"))
    assert check.verdict(result, 5, v4l=True, serial="00000001")[0] == check.WARN
    result = check.parse("", "usb_claim_interface error -6\nFailed to open rtlsdr device #0.\n")
    assert "In use" in check.verdict(result, 5, v4l=True)[1]


@posix
@pytest.mark.parametrize("product,error", [("Blog V4", listen.V4_DRIVER), ("Blog V4L", listen.V4L_DRIVER)])
def test_selected_model_is_checked_when_sysfs_identity_is_unavailable(tmp_path, product, error):
    # USB inventory may not have yielded a model yet. rtl_fm's selected-device
    # listing is still useful evidence, and is read before the first PCM batch.
    tools = Tools(said=OLD_DRIVER.replace("Blog V4,", product + ","))
    made = session(tmp_path, wanted=want(98100000, listen.WFM))
    made.record(True)
    stick, made, job = start(tmp_path, tools, made)
    try:
        wait_for(lambda: job.over)
        assert job.state == runner.FAILED and job.error == error
        assert tools.sinks == [] and not listen.recordings(tmp_path / "listen")
        assert stick.holder == ""
    finally:
        stick.close()
        tools.close()


@pytest.mark.parametrize("product,marker,error", [
    ("Blog V4", check.V4_SEEN, listen.V4_DRIVER),
    ("Blog V4L", check.V4L_SEEN, listen.V4L_DRIVER),
])
def test_same_selected_serial_retains_known_usb_model_until_driver_confirms(tmp_path, product, marker, error):
    path = tmp_path / "listen.err"
    path.write_text(OLD_DRIVER.replace("Blog V4,", "Generic,"))
    ear = listen.Ear(path)
    ear.read()
    made = session(tmp_path, serial="00000001", v4=product == "Blog V4", v4l=product == "Blog V4L")
    assert not made._compatible(ear), "an unrecognized model name cannot override known USB identity"
    with path.open("a") as handle:
        handle.write(marker)
    ear.read()
    assert made._compatible(ear)
