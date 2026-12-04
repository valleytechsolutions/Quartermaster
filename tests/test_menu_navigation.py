from quartermaster.ui import recon_screens, screens
from quartermaster.ui.node_screen import NodeMenu
from quartermaster.ui.stats_screen import StatsPages
from tests import test_pi_words
from tests.test_ui import make_app, press

device = test_pi_words.device


def test_each_home_tile_opens_and_returns_with_directional_controls(device, tmp_path):
    app = make_app(tmp_path, country_set=True)
    destinations = (screens.Wardrive, recon_screens.Recon, screens.Logs, screens.Uploads,
                    screens.Hardware, screens.Settings, StatsPages, NodeMenu)
    try:
        assert len(screens.Home.TILES) == len(destinations)
        for index, destination in enumerate(destinations):
            assert app.screen.index == index
            press(app, "ENTER")
            assert isinstance(app.screen, destination)
            if destination is screens.Wardrive:
                press(app, "ENTER", "ENTER")
                assert isinstance(app.screen, screens.Summary)
            press(app, "ESC")
            assert isinstance(app.screen, screens.Home)
            press(app, "RIGHT")
        assert app.screen.index == 0
    finally:
        app.shutdown()
