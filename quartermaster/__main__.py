"""Entry point: `python3 -m quartermaster`, installed as /usr/share/APPLaunch/bin/quartermaster."""

import argparse
from contextlib import ExitStack
import os
import signal
import sys
import tempfile
import threading


def scout_power_startup(rails, profile, *, cardputer=False, paused=False):
    """A confirmed Scout owns top power independently of the chosen GPS."""
    if not cardputer or paused:
        return None, ''
    from quartermaster.nodes.scout_companion import runtime_power_claim
    from quartermaster.system.power import RAILS
    try:
        return runtime_power_claim(rails, profile, cardputer=True), ''
    except OSError as exc:
        # Keep USB GPS available without repeating the failed top write.
        rails.paths = [path for path in rails.paths if path != RAILS[0]]
        return None, str(exc)


def handoff_cap_request(app, worker):
    """Activate only after the app and its GPS owner have completed shutdown."""
    target = getattr(app, '_cap_profile_target', None)
    if target is None:
        return False
    import logging
    if worker.is_alive():
        logging.getLogger(__name__).warning('Cap activation cancelled: GPS cleanup has not finished; no helper was started')
        return False
    from quartermaster.system import cap_profile_client, faults
    try:
        cap_profile_client.handoff(target, action='remember')
    except OSError:
        faults.note('Cap activation handoff')
    else:
        logging.getLogger(__name__).warning('Cap activation cancelled: the installed app handoff was unavailable')
    return False


def handoff_update_request(app, worker):
    """The shared updater is eligible only after normal owners and GPS stop."""
    target = getattr(app, '_update_target', None)
    if target is None:
        return False
    import logging
    if worker.is_alive():
        logging.getLogger(__name__).warning('Update cancelled: GPS cleanup has not finished; no installer was started')
        return False
    from quartermaster.system import update_client, selfupdate
    try:
        update_client.handoff(*target, *app._update_restart)
    except (OSError, ValueError):
        logging.getLogger(__name__).exception('Update handoff failed before the installer started')
    import json
    os.environ[update_client.NOTICE] = json.dumps(update_client.failure(
        'The update could not start. The existing app has reopened.', uncertain=False, restart_safe=True))
    selfupdate.restart(argv=update_client.restart_arguments(*app._update_restart))
    return False


def restart_linked_app(app, worker, display, cleanup):
    """Keep the existing DIY display link while normal resources shut down."""
    from quartermaster.system import selfupdate
    with display.link.dup() as link:
        cleanup.close()
        link.set_inheritable(True)
        os.environ['QUARTERMASTER_HAT_FD'] = str(link.fileno())
        try:
            if getattr(app, '_update_target', None) is not None:
                handoff_update_request(app, worker)
            else:
                selfupdate.restart()
        finally:
            os.environ.pop('QUARTERMASTER_HAT_FD', None)


def main(argv=None, *, scout_profile=None):
    parser = argparse.ArgumentParser(prog="quartermaster", description="Quartermaster wardriver")
    parser.add_argument("--display", choices=("cardputer", "st7735-128", "st7789-240", "r36max"), default="cardputer",
                        help="CardputerZero, Waveshare 1.44-inch / 1.3-inch LCD HAT, or R36MAX")
    parser.add_argument("--no-splash", action="store_true", help="skip the boot animation")
    parser.add_argument("--probe", action="store_true", help="print the adapters and GPS ports found, then exit")
    parser.add_argument("--version", action="store_true", help="print the version, then exit")
    parser.add_argument("--pi-aio-config", help="verified Pi 5 DIY AIO wiring profile (Waveshare only)")
    args = parser.parse_args(argv)
    os.umask(0o077)
    # iw and the other radio tools live in /usr/sbin. The launcher's PATH has it, but a login shell's PATH on
    # Raspberry Pi OS does not, and without it a `quartermaster` started from a terminal finds no Wi-Fi bands
    # and cannot scan.
    path = [d for d in os.environ.get("PATH", "/usr/bin:/bin").split(os.pathsep) if d]
    os.environ["PATH"] = os.pathsep.join(path + [d for d in ("/usr/sbin", "/sbin") if d not in path])

    from quartermaster import __version__
    from quartermaster.system import config, hardware, topboard
    if args.version:
        print(__version__)
        return 0
    cardputer = args.display == "cardputer"
    handheld = args.display == "r36max"
    cfg = config.load()
    if args.pi_aio_config and (cardputer or handheld):
        print("The Pi AIO profile is only available on Waveshare DIY builds.", file=sys.stderr)
        return 2
    cap_startup_reason = ''
    if cardputer:
        # Confirm a new boot's fitted cap before profile discovery, TopBoard,
        # probes, GPIO power or GPS. This gate never restores automatically.
        from quartermaster.system import cap_startup
        cap_startup_reason = cap_startup.begin(probe=args.probe, cfg=cfg)
    aio = None
    if not cardputer and not handheld:
        from quartermaster.system import pi_aio
        try:
            if args.pi_aio_config:
                from pathlib import Path
                if not Path(args.pi_aio_config).is_file():
                    raise ValueError("The requested AIO configuration file does not exist")
            selected = pi_aio.load(args.pi_aio_config or pi_aio.DEFAULT_CONFIG, args.display)
            if selected.selected:
                aio = selected
                if cfg.get("pi_hat") == "hg":
                    raise ValueError("The Zero 2 W HG HAT and Pi 5 AIO profiles cannot be combined")
                if "QUARTERMASTER_HAT_FD" in os.environ:
                    raise ValueError("AIO wiring requires the direct DIY display owner; launcher bridge is not qualified")
        except (ValueError, OSError) as exc:
            print("Cannot enable Pi AIO: %s" % exc, file=sys.stderr)
            return 2
    connector_mode = "auto"
    if cardputer:
        from quartermaster.nodes import scout_route
        connector_mode = scout_route.effective(cfg)
        if connector_mode in ("usb", "gpio") or cap_startup_reason:
            scout_profile = None
    if cardputer and not cap_startup_reason and scout_profile is None and connector_mode not in ("usb", "gpio"):
        from quartermaster.nodes.scout_profile import approved
        scout_profile = approved(cardputer=True) if connector_mode == "auto" else None
        if scout_profile is None:
            from quartermaster.nodes.scout_companion_profile import approved as companion_approved
            scout_profile = companion_approved(cardputer=True, cfg=cfg)
    companion_top_reserved = bool(cap_startup_reason)
    if cardputer and not cap_startup_reason:
        # Routing, power and GPS below all follow this one look at the header's owners.
        header = cap_startup.inspect()
        cap_startup_reason = header.reason
        if cap_startup_reason:
            scout_profile = None
        companion_top_reserved = bool(cap_startup_reason) or scout_route.reserved(
            scout_profile, cfg, cardputer=True, header=header)
    board = topboard.TopBoard(cfg.get("top_board", "standard"), module=cfg.get("top_module", "none"),
                             cardputer=cardputer and not companion_top_reserved)
    usb_gps_serial = os.environ.get("QUARTERMASTER_USB_GPS_SERIAL", "")

    def gps_ports():
        ports = hardware.gps_candidates(cardputer=cardputer and not board.active and not cap_startup_reason)
        if board.gps_enabled:
            port = board.gps_port()
            if port:
                ports.append({"path": port, "kind": "uart", "usb_id": "", "label": "PALPack GPIO GPS", "likely": True})
        if handheld and usb_gps_serial:
            from quartermaster.system import cp2104_gps
            ports.extend(cp2104_gps.candidate(usb_gps_serial))
        return ports

    if args.probe:
        from quartermaster.lora import sx1262
        print("display  %s" % args.display)
        if aio is not None:
            print("aio   HG Raspberry Pi AIO; isolated Waveshare wiring; GPS via gpsd")
        for adapter in hardware.wifi_adapters():
            print("wifi  %(interface)s  %(label)s  bands=%(bands)s  usb=%(usb_id)s  driver=%(driver)s" % adapter)
        for adapter in hardware.stalled_usb_adapters():
            title, detail = hardware.stall_words(hardware.explain(adapter))
            print("wifi  (not starting)  %s  usb=%s  port=%s  %s" % (title, adapter["usb_id"], adapter["port"], detail))
        for port in gps_ports():
            print("gps   %(path)s  %(label)s" % port)
        if cap_startup_reason:
            print("top   %s" % cap_startup_reason)
        elif companion_top_reserved:
            print("top   Pingequa Companion approved; top USB and LoRa cap probes paused")
        elif board.gps_enabled:
            print("top   PALPack selected; USB scanner + GPIO GPS, manual power; LoRa cap probes paused")
        elif board.active:
            print("top   %s selected; Cap/Grove UART and LoRa cap probes paused" % board.label)
        elif cardputer:
            cap = sx1262.Cap(usb_selected=scout_route.usb_wanted(cfg, mode=connector_mode))
            cap.start()
            cap.wait(10)
            print("lora  Cap LoRa-1262: %s" % ("found" if cap.found else sx1262.WORDS.get(cap.state, cap.state)))
        from quartermaster.lora import usbstick
        for stick in usbstick.find():
            print("lora  %s  usb=%s  port=%s  serial=%s" % (usbstick.label(stick), stick.product or "(no name)",
                                                           stick.port, stick.serial or "-"))
        return 0

    connector_fault = bool(cap_startup_reason) or cardputer and connector_mode != "auto" and scout_route.legacy_present()
    if cardputer and connector_mode == "gpio" and not connector_fault:
        connector_fault = not scout_route.prepare_accessories()
    if cardputer and connector_mode == "scout" and not connector_fault:
        ready, _ = scout_route.prepare_gpio(cardputer=True)
        if ready:
            from quartermaster.nodes.scout_companion_profile import approved as companion_approved
            scout_profile = companion_approved(cardputer=True, cfg=cfg)
        else:
            scout_profile = None  # Keep the header reserved; expose the prerequisite in Settings.
    if not cardputer and cfg.get("gps_source") == "/dev/ttyS0":
        cfg["gps_source"] = "auto"  # A setting carried over from a Cardputer's Cap / Grove connector.
    linked_hat = not cardputer and not handheld and "QUARTERMASTER_HAT_FD" in os.environ
    preserve_cap_frame = False
    with ExitStack() as cleanup:
        try:
            if cardputer:
                from quartermaster.ui.display import FramebufferDisplay
                from quartermaster.ui.keys import EvdevInput
                display = FramebufferDisplay()
                cleanup.callback(lambda: display.close(clear=False)
                                 if preserve_cap_frame and not worker.is_alive() else display.close())
                keyboard = EvdevInput()
            elif handheld:
                from quartermaster.ui.r36max import HandheldIO
                display = keyboard = HandheldIO()
            elif linked_hat:
                from quartermaster.ui.hat_link import HatLink
                display = keyboard = HatLink(args.display)
            else:
                # lgpio opens a notification FIFO relative to its working directory at import.
                # Keep the pipe private, then return to the caller's directory before opening logs.
                gpio_dir = cleanup.enter_context(tempfile.TemporaryDirectory(prefix="quartermaster-gpio-"))
                with ExitStack() as startup:
                    startup.callback(os.chdir, os.getcwd())
                    os.chdir(gpio_dir)
                    if "LG_WD" in os.environ:
                        startup.callback(os.environ.__setitem__, "LG_WD", os.environ.pop("LG_WD"))
                    from quartermaster.ui.hat import HatDisplay, HatInput
                    display = HatDisplay(args.display, wiring=aio) if aio is not None else HatDisplay(args.display)
                    cleanup.callback(display.close)
                    keyboard = HatInput(wiring=aio) if aio is not None else HatInput()
            cleanup.callback(keyboard.close)
        except (OSError, ImportError) as exc:
            print("Cannot open %s display or controls: %s" % (args.display, exc), file=sys.stderr)
            return 2
        intro = None
        if not cardputer and not handheld and cfg.get("hat_rotation", 0):
            from quartermaster.ui.orientation import apply
            apply(display, keyboard, cfg["hat_rotation"])
        # SDL display calls stay on the main thread, including any splash frames.
        if not handheld and not args.no_splash and cfg.get("splash", True):
            from quartermaster.ui.splash import Intro
            intro = Intro(display, None if cardputer else display.width, cfg.get("boot_style"))
            cleanup.callback(intro.stop)

        from quartermaster.lora import sx1262
        from quartermaster.online import updates_check
        from quartermaster.system import faults, selfupdate
        from quartermaster.logbook import wigle
        from quartermaster.ui.gfx import GREEN
        from quartermaster.modes.engine import DEFAULT_ROOT
        from quartermaster.logbook.gnss import GPS
        from quartermaster.system.power import Rails
        from quartermaster.ui.app import App, HardwareWatch
        faults.path = DEFAULT_ROOT / "errors.log"
        from quartermaster.alerts import tones
        try:
            (DEFAULT_ROOT / tones.SOUNDS).mkdir(parents=True, exist_ok=True)   # there to copy your own sounds into
        except OSError:
            pass
        from quartermaster.system.power import RAILS
        rails = Rails(()) if cap_startup_reason or board.gps_enabled else Rails(RAILS[1:]) if board.active else Rails() if cardputer else Rails(())
        cleanup.callback(rails.restore_all)
        cleanup.callback(board.close)
        board.prepare()
        scout_power, power_error = scout_power_startup(rails, scout_profile, cardputer=cardputer,
                                                       paused=bool(cap_startup_reason))
        if scout_power is not None:
            cleanup.callback(rails.restore, scout_power)
        if power_error:
            cap_startup_reason, connector_fault = power_error, True
        gps = GPS(cfg.get("gps_source", "auto"), candidates=gps_ports, rails=rails, power=cfg.get("gps_power", True))
        if cap_startup_reason:
            gps.allow_uart = False
        if cardputer and not board.active:
            # Reserve the UART before the first GPS search. USB GPS remains
            # eligible; an explicit UART GPS preference blocks C5 Serial.
            if scout_route.serial_enabled(cfg, reserved=companion_top_reserved or connector_fault):
                gps.allow_uart = False
        if board.active:
            gps.allow_uart = board.gps_enabled
            if board.gps_enabled:
                gps.uart_guard = board.gps_port
        stopped = threading.Event()
        worker = threading.Thread(target=gps.run, args=(stopped,), daemon=True, name="gps")
        worker.start()
        cleanup.callback(worker.join, 3)
        cleanup.callback(stopped.set)
        updates = updates_check.check if cardputer else updates_check.check_pi
        extra, watch = {}, {}
        if not cardputer and not handheld and cfg.get("pi_hat") == "hg":
            from quartermaster.system.hg_hat import HGHat
            hat = HGHat(args.display, selected=True)
            extra["diy_hat"], watch["battery_reader"] = hat, hat.battery
        if board.active:
            extra["top_board"] = board
        if cardputer and scout_profile is not None:
            extra["scout_profile"] = scout_profile
        if connector_fault:
            extra["top_connector_fault"] = True
        if cap_startup_reason:
            extra["cap_startup_reason"] = cap_startup_reason
        cap = sx1262.Cap(rails, cardputer=cardputer, reserved=board.active or companion_top_reserved or connector_fault)
        if aio is not None:
            extra["pi_aio"] = aio
            cap = sx1262.AioCap(enabled=True, wiring_ready=aio.ready, tcxo_voltage=aio.tcxo_voltage)
        app = App(display, keyboard, gps, cfg, root=DEFAULT_ROOT, splash=not args.no_splash, intro=intro,
                  hw=HardwareWatch(gps_ports=gps_ports, **watch),
                  cap=cap,
                  updates=None if handheld else updates, **extra)
        app._update_restart = (args.display, args.pi_aio_config)
        wigle.prune_empty(app.logs_dir)

        def stop(*_):
            app.running = False
            stopped.set()
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            signal.signal(sig, stop)
        replaced = selfupdate.updated_from()
        if replaced and replaced != __version__:
            app.toast("Updated from %s to %s." % (replaced, __version__), GREEN, 6)
        app.run()
        if cardputer and getattr(app, '_cap_profile_target', None) in ('scout', 'lora'):
            try:
                display.show(app.cap_handoff_frame(app._cap_profile_target))
                preserve_cap_frame = True
            except Exception:
                faults.note('Cap handoff display')
        update = getattr(app, '_update_target', None)
        if update is not None and (cardputer or linked_hat):
            try:
                display.show(app.update_handoff_frame(update[1]))
                preserve_cap_frame = cardputer
            except Exception:
                faults.note('Update display')
        if linked_hat and (isinstance(getattr(app, "restart_for", None), str) or
                           getattr(app, '_update_target', None) is not None):
            restart_linked_app(app, worker, display, cleanup)
            return 0
    handoff_update_request(app, worker)
    if cardputer:
        handoff_cap_request(app, worker)
    if isinstance(getattr(app, "restart_for", None), str):
        selfupdate.restart()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
