"""A serial port is free again after a failed open, whatever kind of error the open raised."""

import pytest

from quartermaster.nodes import esp32
from quartermaster.system import hardware


class TermiosError(Exception):
    """termios.error is not an OSError, and pyserial lets it through when a port goes away while it opens."""


@pytest.mark.parametrize("error", [TermiosError(5, "Input/output error"), OSError(19, "No such device"),
                                   ValueError("bad port")])
def test_a_port_that_fails_while_it_opens_is_left_free_for_the_gps(error):
    class Port:
        def open(self):
            raise error
    real = "/dev/ttyTEST-lease"
    manager = esp32.NodeManager(serial_factory=Port)
    assert manager._probe(real, real) is False
    assert hardware.port_holder(real) is None
    assert hardware.hold_port(real, "gps")
    hardware.let_go_port(real, "gps")
