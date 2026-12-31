"""Exercise the real native hub relay with an idle Wi-Fi scanning state."""

import shutil
import subprocess

import pytest

from tests.test_node_startup import MAIN, function


def test_idle_native_hub_relays_aircraft_and_clock_without_starting_wifi(tmp_path):
    cc = shutil.which("cc") or shutil.which("gcc")
    if not cc:
        pytest.skip("A native C compiler is required for hub relay checks")
    source = r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <string.h>
#include "wire.h"
#define NODE_SCOUT_GPIO_FLOW 0
#define portMAX_DELAY 0
typedef struct {uint8_t mac[6], data[WIRE_FRAME_MAX]; int len, rssi; uint32_t received_at;} radio_rx_t;
typedef int jc_t;
static struct {bool running;} node;
static wire_peer_t peer;
static char line[PROTO_LINE_MAX+1], received[PROTO_LINE_MAX+1];
static uint8_t frame[WIRE_FRAME_MAX], sent[WIRE_FRAME_MAX];
static unsigned relayed, received_count;
static int sent_len, lock;
static bool fits=true;
static wire_peer_t *find(const uint8_t *mac) {return !memcmp(mac,peer.mac,6)?&peer:NULL;}
static bool member(const wire_peer_t *p) {return p->state==PEER_UP;}
static void heard_via(wire_peer_t *p,const char *l,size_t n,uint32_t now) {assert(false);}
static void uplink_raw(const char *l,int n) {assert(n<(int)sizeof(received));memcpy(received,l,n);received[n]=0;received_count++;}
static bool uplink_raw_fits(size_t n) {assert(n>0);return fits;}
static int radio_max(void) {return WIRE_FRAME_MAX;}
static void radio_send(const uint8_t *mac,const uint8_t *f,int n) {assert(n>0);memcpy(sent,f,n);sent_len=n;}
static int carry_for(wire_peer_t *p,int n) {assert(false);return n;}
static void drop_admit(const uint8_t *mac) {assert(false);}
static void shown(wire_peer_t *p,uint32_t now) {assert(false);}
static void xSemaphoreTake(int a,int b) {}
static void xSemaphoreGive(int a) {}
static jc_t *jc_find(const uint8_t *mac) {return NULL;}
static void jc_cmd(jc_t *j,const char *cmd,uint32_t now) {assert(false);}
static uint32_t node_ms(void) {return 100;}
'''
    source += function("hub.c", "const char *hub_to(") + "\n"
    source += function("hub.c", "static void relay(") + "\n"
    source += function("hub.c", "static void data(") + "\n"
    source += r'''
int main(void) {
    const uint8_t mac[6]={0x10,0x20,0x30,0x40,0x50,0x60};
    wire_peer_init(&peer,mac,PEER_UP,1);
    node.running=false;
    proto_cmd_t command={.name="TO",.argc=4};
    command.argv[0]="102030405060";command.argv[1]="CLOCK";
    command.argv[2]="0123456789abcdef";command.argv[3]="fedcba9876543210";
    uint8_t destination[6];char routed[WIRE_CMD_MAX];
    assert(wire_remote_ok("CLOCK"));
    assert(!wire_to_args(&command,destination,routed,sizeof(routed)));
    assert(!hub_to(destination,routed));
    assert(peer.ncmd==1 && !node.running);
    const char *report="@D,12,1,0123456789abcdef,00000001,00000064,00000064,abcdef,1,10000000,20000000,,,,,,1";
    uint8_t storage[512];wire_out_t out;
    wire_out_init(&out,storage,sizeof(storage),1);
    assert(!wire_out_add(&out,100,report,strlen(report)));
    radio_rx_t rx={.rssi=-55};memcpy(rx.mac,mac,6);
    wire_data_t header={.session=10,.now=200};
    rx.len=wire_out_frame(&out,rx.data,sizeof(rx.data),&header);
    assert(rx.len>0);data(&rx,300);
    assert(!node.running && received_count==1 && relayed==1);
    assert(!strncmp(received,"@R,102030405060,",16));
    assert(!memcmp(received+16,report,strlen(report)));
    assert(received[16+strlen(report)]=='*');
    wire_ack_t ack;assert(!wire_ack_get(sent,sent_len,&ack));
    assert(!(ack.flags&WA_RUN) && ack.ncmd==1);
    assert(ack.cmd[0].len==strlen(routed) && !memcmp(ack.cmd[0].line,routed,strlen(routed)));
    /* D timestamps survive age adjustment, retries, and bounded hub pressure. */
    data(&rx,400);assert(received_count==1 && !node.running);
    assert(wire_out_ack(&out,ack.seq,ack.flags)==1);
    assert(!wire_out_add(&out,150,report,strlen(report)));
    rx.len=wire_out_frame(&out,rx.data,sizeof(rx.data),&header);
    fits=false;data(&rx,450);assert(received_count==1);
    assert(!wire_ack_get(sent,sent_len,&ack));
    assert((ack.flags&WA_BUSY) && !(ack.flags&WA_RUN));
    assert(wire_out_ack(&out,ack.seq,ack.flags)==0 && out.len>0);
    fits=true;data(&rx,500);assert(received_count==2 && !node.running);
    assert(!memcmp(received+16,report,strlen(report)));
    return 0;
}
'''
    path, binary = tmp_path / "hub.c", tmp_path / "hub-test"
    path.write_text(source)
    subprocess.run([cc, "-std=c11", "-Wall", "-Werror", "-fsanitize=address,undefined",
                    "-I", str(MAIN), str(path), str(MAIN / "proto.c"), str(MAIN / "wire.c"),
                    "-o", str(binary)], check=True, capture_output=True, text=True)
    subprocess.run([str(binary)], check=True, capture_output=True, text=True)
