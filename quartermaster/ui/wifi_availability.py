"""Explain cached kernel band limits without probing or changing a radio from the UI."""

from quartermaster.system.diagnostics import wifi_band_status
from quartermaster.system.language import message as ui_message
from quartermaster.ui.gfx import AMBER, GOLD, MUTED


def hint(adapter):
    state = wifi_band_status(adapter)
    if state.get("band_availability", {}).get("six_ghz") != "disabled":
        return ""
    rules = state["wifi_regulatory"]
    if rules["state"] == "known" and rules["country"] == "00":
        return ui_message("Check OS Wi-Fi country for 6 GHz")
    return ui_message("6 GHz disabled by Linux")


def rows(radios):
    result = []
    for index, radio in enumerate(radios[:16]):
        state = wifi_band_status(radio)
        if not state:
            continue
        if not result:
            result.append(("", ui_message("Wi-Fi availability"), GOLD))
        available, rules = state["band_availability"], state["wifi_regulatory"]
        country = rules["country"] if rules["state"] == "known" else ui_message("Unknown")
        if country == "00":
            country = ui_message("00 (world)")
        source = (ui_message("Per-radio") if rules["source"] == "phy" else ui_message("Global")) \
            if rules["state"] == "known" else ui_message("Unknown")
        six = {"enabled": ui_message("Enabled"), "disabled": ui_message("6 GHz disabled by Linux"),
               "unreported": ui_message("6 GHz not reported"), "unknown": ui_message("Unknown")}[available["six_ghz"]]
        result.extend((("", ui_message("Radio %d") % (index + 1), GOLD),
                       (ui_message("Driver"), radio.get("driver") or ui_message("Not reported")),
                       (ui_message("USB ID"), radio.get("usb_id") or ui_message("None")),
                       (ui_message("OS Wi-Fi country"), country),
                       (ui_message("Regulatory source"), source),
                       ("6 GHz", six)))
        if available["state"] == "known":
            for band in ("2.4", "5", "6"):
                result.extend(((ui_message("%s GHz enabled") % band, str(available["enabled_counts"][band])),
                               (ui_message("%s GHz disabled") % band, str(available["disabled_counts"][band]))))
        warning = hint(radio)
        if warning:
            result.append(("", warning, AMBER))
    if result:
        result.extend((("", ui_message("OS country is separate from Settings > Country."), MUTED),
                       ("", ui_message("Enabled channels are allowed by Linux, not proof of reception."), MUTED)))
    return result


def software_rows(value):
    """Installed software facts; never claim the running radio loaded a file."""
    if value is None:
        return []
    from quartermaster.system.wifi_software import checked
    value = checked(value)
    missing = ui_message('Unknown')
    packages = value['packages']
    result = [('', ui_message('Wi-Fi software'), GOLD),
              (ui_message('Operating system'), ' '.join(value['os'].get(key, '') for key in ('id', 'version')).strip() or missing),
              ('iw', value['iw'].get('version', missing)),
              (ui_message('MediaTek firmware'), packages.get('firmware-mediatek', missing)),
              (ui_message('Regulatory database'), packages.get('wireless-regdb', missing))]
    if packages.get('gh0st-wifi'):
        result.append(('gh0st-wifi', packages['gh0st-wifi']))
    helper = value['installed_helpers'].get('quartermaster')
    result.append((ui_message('Radio helper'), 'protocol %d / %s' % (helper['protocol'], helper['sha256'][:12])
                   if helper else missing))
    result.append(('', ui_message('Installed versions do not prove loaded firmware or reception.'), MUTED))
    return result
