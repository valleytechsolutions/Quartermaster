"""Exercise the shipped wired Stamp UART contract without driving real pins."""

import re

import pytest

from tests.test_node_startup import MAIN, function, run_c


@pytest.mark.parametrize("failure", [0, 1, 2, 3], ids=["ready", "install", "configure", "pins"])
def test_stamp_uart_mapping_and_failed_setup_cleanup(tmp_path, failure):
    source = (MAIN / "uplink.c").read_text()
    names = ("GPIO_PORT", "GPIO_RX", "GPIO_TX", "GPIO_BAUD", "RX_BUF")
    definitions = "\n".join(re.search(r"^#define " + name + r" .+$", source, re.M)[0] for name in names)
    harness = r'''
#include <assert.h>
#include <stdbool.h>
#include <stddef.h>
#include <string.h>
#define ESP_OK 0
#define UART_NUM_1 1
#define UART_PIN_NO_CHANGE -1
#define GPIO_PULLUP_ONLY 1
typedef struct {int baud_rate, data_bits, parity, stop_bits, flow_ctrl, source_clk;} uart_config_t;
static bool gpio_link;
static int installed, configured, pinned, deleted, pulled;
static int uart_driver_install(int port, int rx, int tx, int queue, void *events, int flags) {
    assert(port == 1 && rx == 512 && tx == 4096 && !queue && !events && !flags);
    installed++; return FAILURE == 1 ? -1 : ESP_OK;
}
static int uart_param_config(int port, const uart_config_t *cfg) {
    assert(port == 1 && cfg->baud_rate == 115200);
    assert(cfg->data_bits == 8 && !cfg->parity && cfg->stop_bits == 1 && !cfg->flow_ctrl);
    configured++; return FAILURE == 2 ? -1 : ESP_OK;
}
static int uart_set_pin(int port, int tx, int rx, int rts, int cts) {
    assert(port == 1 && tx == 7 && rx == 6 && rts == -1 && cts == -1);
    pinned++; return FAILURE == 3 ? -1 : ESP_OK;
}
static int uart_driver_delete(int port) {assert(port == 1); deleted++; return ESP_OK;}
static int gpio_set_pull_mode(int pin, int mode) {
    assert(pin == 6 && mode == GPIO_PULLUP_ONLY); pulled++; return ESP_OK;
}
'''
    harness += function("uplink.c", "static void gpio_init(")
    harness += r'''
int main(void) {
    const uart_config_t cfg = {921600, 8, 0, 1, 0, 42};
    const uart_config_t original = cfg;
    gpio_init(4096, &cfg);
    assert(!memcmp(&cfg, &original, sizeof(cfg)));
    assert(installed == 1 && configured == (FAILURE != 1));
    assert(pinned == (FAILURE == 0 || FAILURE == 3));
    assert(deleted == (FAILURE >= 2));
    assert(pulled == (FAILURE == 0) && gpio_link == (FAILURE == 0));
    return 0;
}
'''
    run_c(tmp_path, "#define FAILURE %d\n" % failure + definitions + "\n" + harness)
