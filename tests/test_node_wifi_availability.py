"""A refusal explains live capability facts without changing node eligibility."""
from copy import deepcopy

import pytest

from quartermaster.nodes import biscuit, jcmk
from quartermaster.system import hardware, radio_choices
from tests.test_radiod import radiod, ask, session, radios as radios
from tests.test_pi_words import device as device

__all__ = ['radios', 'device']  # Register the imported pytest fixtures.


BASE = 'Supported interface modes:\n * managed\n * monitor\nBand 1:\n * 2437 MHz [6] (20.0 dBm)\n'


@pytest.mark.parametrize('tail,state,eligible', [
    ('Band 4:\n * 5975 MHz [5] (12.0 dBm) (no IR)\n * 5995 MHz [9] (12.0 dBm) (passive scanning)\n', 'enabled', True),
    ('Band 4:\n * 5975 MHz [5] (disabled)\n', 'disabled', False),
    ('Band 2:\n * 5180 MHz [36] (20.0 dBm)\n', 'unreported', False),
])
def test_helper_preserves_enabled_passive_and_disabled_distinction(tail, state, eligible):
    info = radiod.parse_phy(BASE + tail)
    assert info['phy_probe'] == 'ok' and info['six_ghz'] == state
    assert set(info['freqs']) == set(hardware.parse_iw_phy(BASE + tail)['freqs'])
    adapter = dict(interface='wlan1', usb=True, driver='mt7921u', connected=False, default_route=False,
                   monitor=info['monitor'], freqs=list(info['freqs']), phy_probe=info['phy_probe'], six_ghz=state)
    before = deepcopy(adapter)
    assert (biscuit.pick_adapter([adapter]) is not None) is eligible
    if not eligible:
        reason = biscuit.why_none([adapter])
        assert ('disabled' in reason) is (state == 'disabled')
        assert ('reports no' in reason) is (state == 'unreported')
        assert len(reason) <= 120
    assert adapter == before


def test_helper_adapter_reply_retains_query_failure_without_radio_changes(radios):
    radios.fail.add(('iw', 'phy', 'phy1', 'info'))
    helper, connection = session(radios)
    try:
        reply = ask(connection, cmd='adapters')['adapters']
    finally:
        helper.close_session(connection)
    one = next(a for a in reply if a['interface'] == 'wlan1')
    assert one['freqs'] == [] and one['phy_probe'] == 'failed' and one['six_ghz'] == 'unknown'
    assert 'check unavailable' in biscuit.why_none([one])
    assert not any('add' in words or 'set' in words or 'scan' in words for words in radios.calls)


@pytest.mark.parametrize('fields,needle', [
    ({'phy_probe': 'failed', 'six_ghz': 'unknown'}, 'check unavailable'),
    ({'phy_probe': 'unknown', 'six_ghz': 'unknown'}, 'check unavailable'),
    ({'phy_probe': 'ok', 'six_ghz': 'disabled'}, 'Linux has disabled'),
    ({'phy_probe': 'ok', 'six_ghz': 'unreported'}, 'driver reports no'),
    ({}, 'No 6 GHz channels'),
])
def test_new_and_older_helper_refusals(fields, needle):
    adapter = dict(interface='wlan1', usb=True, driver='mt7921u', monitor=True,
                   connected=False, default_route=False, freqs=[2437, 5180], **fields)
    assert biscuit.pick_adapter([adapter]) is None
    assert needle in biscuit.why_none([adapter])
    assert len(biscuit.why_none([adapter])) <= 120
    assert issubclass(jcmk.JcmkLink, biscuit.NodeLink)


@pytest.mark.parametrize('change', [dict(connected=True), dict(default_route=True), dict(monitor=False),
                                  dict(driver='other'), dict(usb=False), dict(freqs=[5975])])
def test_diagnostic_claims_cannot_override_existing_node_gates(change):
    adapter = dict(interface='wlan1', usb=True, driver='mt7921u', monitor=True,
                   connected=False, default_route=False, freqs=[2437, 5975], phy_probe='ok', six_ghz='enabled')
    assert biscuit.pick_adapter([adapter]) is adapter
    adapter.update(change)
    assert biscuit.pick_adapter([adapter]) is None


def test_a7500_label_does_not_advertise_6ghz_or_grant_a_band():
    label = hardware.USB_ADAPTERS['0846:9065']
    assert 'A7500' in label and 'dual-band' in label and 'tri-band' not in label
    adapter = dict(label=label, external=True, **hardware.parse_iw_phy(BASE + 'Band 2:\n * 5180 MHz [36] (20 dBm)\n'))
    assert radio_choices.supported_bands(adapter) == ['2.4', '5']
    assert all('6' not in mode for mode, _, _ in radio_choices.wifi_options(adapter))


@pytest.mark.parametrize('state,probe', [('unknown', 'failed'), ('disabled', 'ok'), ('unreported', 'ok')])
def test_node_refusal_survives_worker_and_fits_every_display(device, tmp_path, monkeypatch, state, probe):
    from quartermaster.ui import biscuit_screen, gfx
    from tests.test_biscuit import FakeClient, drawn_in, wait_for
    from tests.test_ui import make_app, press

    adapter = dict(interface='wlan1', usb=True, driver='mt7921u', monitor=True, freqs=[2437, 5180],
                   connected=False, default_route=False, phy_probe=probe, six_ghz=state)

    class Client(FakeClient):
        def request(self, cmd, **_):
            self.requests.append(cmd)
            assert cmd == 'adapters'
            return {'adapters': [adapter]}

    monkeypatch.setattr(biscuit, 'ADAPTER_WAIT', 0)
    client = Client()
    app = make_app(tmp_path)
    app.biscuit = biscuit.BiscuitLink(connect=lambda: (client, 'ready', ''))
    app.push(biscuit_screen.BiscuitNode())
    press(app, 'ENTER')
    assert wait_for(lambda: app.biscuit.state == biscuit.FAILED)
    assert app.biscuit.error == biscuit.why_none([adapter])
    assert ' '.join(drawn_in(app, monkeypatch, gfx.RED)) == app.biscuit.error
    assert client.requests == ['adapters'] and client.closed.is_set()
    app.shutdown()
