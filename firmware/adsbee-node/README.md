# ADSBee aircraft-node component

This optional component integrates decoded aircraft reception with the native
Quartermaster ESP-NOW hub. It is an extension to the ADSBee application, not a
replacement scanner image. The [user guide](../../docs/guide/adsbee-wireless.md)
describes operation and pending physical checks; [PROTOCOL.md](PROTOCOL.md)
defines the aircraft record and clock ownership.

## Source assembly

Use the official [PantsForBirds/adsbee source](https://github.com/PantsForBirds/adsbee)
at commit `68e9100370b3b6442be75ceebbee3d2c40073f3c`. Apply the matching integration
patch from `patches/` to that clean checkout, then export this component:

```sh
git -C /path/to/adsbee apply --check /path/to/Quartermaster/firmware/adsbee-node/patches/adsbee-68e9100370b3.patch
git -C /path/to/adsbee apply /path/to/Quartermaster/firmware/adsbee-node/patches/adsbee-68e9100370b3.patch
python3 firmware/adsbee-node/export_component.py /path/to/adsbee/firmware/adsbee_1090/esp/components/qm_adsbee
```

The exporter takes native transport code from this same Quartermaster tree.
It refuses changed adaptation anchors and writes `SOURCE.json` with hashes of
the native inputs and generated component. Keep the accompanying GPL-3.0 license.
Do not mix an arbitrary native transport revision with this component.

Use ADSBee's ESP-IDF 5.4.4 environment and enable `CONFIG_QM_ADSBEE_RELAY` in
menuconfig. Follow the patched ADSBee `main/quartermaster/README.md` for its
RP2040 command changes, upstream build requirements and runtime controls.
Building the S3 binary alone does not create a complete ADSBee installation.
The matching native hub uses the normal [node firmware build](../README.md).
An older distributed hub binary is not assumed to relay the new clock commands.

## Ownership and bounds

ADSBee owns its receiver hardware and aircraft dictionary. Its adapter supplies
verified RF observation timestamps, then offers bounded decoded records without
waiting for wireless acknowledgement. The native transport handles pairing and
its existing radio protection. This component has a separate pairing namespace,
a 32-record queue and a five-second host clock lease. It does not advertise
Wi-Fi or Bluetooth scanning capabilities.

The host node manager owns the bridge. The recorder and viewer subscribe to
decoded snapshots, with no additional GPS or serial owner. Global Wi-Fi node
start/stop commands do not control this aircraft lease. Session replacement,
unpairing and stop retire queued aircraft records. A report already in flight
is still rejected by the host if its session has been retired.

## Validation

Portable tests cover the C record encoder, host clock/cache rules, simulated
RTOS lifecycle failures and actual native outbox retirement. Linux regression
tests cover aircraft consumers, node capability isolation and existing scanning
and GPS behavior. Full S3 builds verify both configuration branches. These are
software checks; receiver reception, pairing, RF loss/reconnect, combined-image
installation and long-duration performance require separate physical acceptance.
