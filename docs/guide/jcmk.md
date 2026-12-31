# JCMK node

[Back to the guide](README.md)

JCMK node mode makes Quartermaster a **6 GHz node** for JustCallMeKoko's [ESP32 Dual Band Wardriver](https://github.com/justcallmekoko/ESP32DualBandWardriver), the C5 Wardriver. The Dual Band Wardriver runs the wardrive in **Core** mode and logs everything with its own GPS. Its own nodes scan 2.4 and 5 GHz. Quartermaster adds the 6 GHz band.

It is in the **Node** menu: press **N** on the menu, or open **Node**, the last tile, with the Biscuit Shop and JCMK logos. Then choose **JCMK node**. While the node runs, the line under the tile and the line beside **JCMK node** say what it is doing, such as **Scanning**.

<p align="center">
  <img src="../screens/jcmk.png" width="320" alt="The JCMK Node screen before the node is started: what to do, with the JCMK logo">
  <img src="../screens/jcmk-pairing.png" width="320" alt="JCMK Node listing two cores that answered, with how strong each one is heard">
</p>

In node mode Quartermaster works like JustCallMeKoko's own Pager node, the C5 Wardriver node payload for the Hak5 Pager in his [Pager payloads](https://github.com/justcallmekoko/wifipineapplepager-payloads):

- It joins the core as an **external 6 GHz node**, as the Pager node does. The core lists it on its **Nodes** screen as **6G EXT**, after the last two parts of the node's address.
- It scans **6 GHz only**. About every 1.5 seconds it goes back to 2.4 GHz channel 6 for a moment to talk to the core, and a network it hears there is never sent.
- It sends each network it hears to the core, up to 3 times, until the core confirms that it got it. A network is sent again at most every 30 seconds.
- The core gives it no channels. The core's own nodes keep their share of the 2.4 and 5 GHz channels.

The Dual Band Wardriver can also be a node of Quartermaster: with ESP-NOW encryption off, Quartermaster's hub takes it in as a wireless node and gives it channels. See [Dual Band Wardriver and Piglet nodes](nodes.md#dual-band-wardriver-and-piglet-nodes). JCMK node mode is the other way round.

## What you need

The same capability check runs on CardputerZero and both DIY Waveshare displays: an eligible USB
adapter must expose usable 6 GHz channels, monitor support and the channel-6 control link. An ESP32-C5
is a 2.4/5 GHz radio and does not provide 6 GHz reception. Node mode's temporary monitor interface
does not change the saved wardrive Monitor selection.

- A **6 GHz USB Wi-Fi adapter**: a Wi-Fi 6E adapter with an MT7921AU or MT7925U chip, such as the ALFA AWUS036AXM. The built-in Wi-Fi has no 6 GHz. See [Wi-Fi adapters](wifi-adapters.md).
- A Wi-Fi country that allows 6 GHz. In most countries it does.
- An ESP32 Dual Band Wardriver in **Core** mode, with **ESP-NOW encryption off**. Its 6 GHz nodes only work with encryption off, as with the Pager node. Firmware v2.4.1 or newer, which JustCallMeKoko's Pager node needs too, confirms each network it gets.
- Deep scan's radio helper, which comes with Quartermaster. Node mode uses it even when Deep scan is off.

## Pick your core

The first start lists the cores around you, and you pick yours once. Quartermaster keeps it, as the Pager node does.

1. Plug in the 6 GHz adapter. Turn on the Dual Band Wardriver and set it to Core mode, with ESP-NOW encryption off.
2. Press **N** on the menu, choose **JCMK node** and press **OK** to open it. Press **OK** again to start.
3. The screen says **Pick a core** and lists each core that answers, with its address and how strong it is heard. A core shows its own address on its **Nodes** screen. Move to yours with **F** and **X**, and press **OK**.
4. The screen says **Waiting** until the core answers, then **Scanning**. On the core's Nodes screen, Quartermaster shows as **6G EXT**.

While the cores are listed, **OK** picks one, so press **S** to stop the node instead. If the core you are on stops answering just as you press **OK**, the screen says "That core stopped answering. Pick one again." and picks nothing.

Every later start joins the same core. The JCMK Node screen shows its address at the bottom while the node is off. To pick another core, press **P** while the node is off. The next start lists the cores again.

## Use node mode

1. Open **Node > JCMK node** and press **OK** to start, if it is not running yet.
2. Start a wardrive on the Dual Band Wardriver. The screen says **Scanning** and counts:
   - **6 GHz heard**: networks the adapter heard on 6 GHz.
   - **Sent**: networks the core confirmed. With a core that confirms nothing, the networks sent to it.
   - **Updates**: the same, counting a network again each time it is sent.
   - **Waiting**: networks waiting for the next moment on channel 6.
3. **Esc** goes back. Node mode keeps running, and the menu shows its state under the **Node** tile.
4. Press **OK** on the JCMK Node screen to stop. While the screen says **Pick a core**, **OK** picks a core instead, so press **S** to stop. The adapter goes back to normal.

<p align="center">
  <img src="../screens/jcmk-node.png" width="320" alt="The JCMK Node screen while it scans 6 GHz for its core: 96 networks heard and 88 sent">
</p>

While node mode runs, a wardrive and Recon wait: node mode scans 6 GHz and nothing else. Stop it first. Only one node mode runs at a time, so stop [Biscuit node](biscuit.md) mode before you start this one.

| The screen says | What to do |
| --- | --- |
| Pick a core | Choose your core with **F** and **X** and press **OK**. If no core is listed, set the Dual Band Wardriver to Core mode with ESP-NOW encryption off. **S** stops the node. |
| Waiting | The core does not answer. Turn it on, set it to Core mode with ESP-NOW encryption off, and keep it near. To pick another core, stop the node and press **P**. |
| Scanning | Start a wardrive on the Dual Band Wardriver. |
| Encryption on | The core talks to its own nodes encrypted. Turn ESP-NOW encryption off on the core. Its 6 GHz nodes need it off. Nothing is sent while it is on. A core with encryption on and no nodes of its own shows **Not confirmed** instead. |
| Not confirmed | The core confirms none of the networks it gets. A core with ESP-NOW encryption on never confirms them, and neither does firmware older than v2.4.1. Turn encryption off, or update the Dual Band Wardriver. Quartermaster keeps sending every network, without waiting. |
| Plug in a 6 GHz USB adapter | No USB adapter is plugged in. |
| USB Wi-Fi capability check unavailable | The helper could not obtain a usable channel report. Open Wi-Fi availability and retry; this does not establish that the adapter lacks 6 GHz. |
| Linux has disabled 6 GHz on the USB adapter | Linux lists 6 GHz frequencies but marks them disabled. Check the actual OS Wi-Fi country, driver and firmware; Quartermaster does not enable these frequencies. |
| USB driver reports no 6 GHz channels | The channel query succeeded without any 6 GHz frequencies. Check the exact adapter model, driver and firmware. A model label alone does not grant 6 GHz support. |
| No 6 GHz channels on the USB adapter | An older helper reports no enabled 6 GHz channels without distinguishing a failed query, disabled frequencies and absent frequencies. See [6 GHz troubleshooting](six-ghz.md). |
| Node mode needs a 6 GHz adapter with an MT7921AU or MT7925U chip | The adapter has 6 GHz, but node mode works only with these two chips, such as the ALFA AWUS036AXM. |
| The 6 GHz adapter has no monitor mode | The adapter's driver gives no monitor mode, so it cannot hear or send node messages. |
| Node mode talks on 2.4 GHz channel 6, and the 6 GHz adapter does not have it | The Wi-Fi country leaves out channel 6. |
| The 6 GHz adapter is in use for a network | Disconnect the adapter from the network first. |
| The 6 GHz adapter went away. Plug it back in and press OK to start again. | The adapter was pulled out or lost power while node mode ran. Plug it back in and press **OK**. |
| The radio helper is still the last version. Try again in a minute. | You updated Quartermaster a moment ago. The helper of the older version is still running, and it closes by itself. Wait a minute and press **OK** again. |

## Connection and receipt checks

The host preserves early live replies during startup and ignores callbacks from an old connection.
Stopping while startup is pending prevents the remaining startup steps after that cancellation is
observed, and a late helper connection is closed. Short receive interruptions or buffer overruns are
retried within a bounded budget; persistent failure or removal stops the node through normal cleanup.

`Adapter ACK unavailable` reports a driver that could not create the optional active radio
acknowledgment interface. The existing compatibility path remains available. This is separate from
the Core's application-level receipt for a network.

JCMK text control frames must have the protocol's fixed 212-byte size and a declared text length no
greater than 200 bytes. A receipt must come from the selected Core and match both the outstanding
counter and the exact expected `W6,<MHz>` text. A malformed or wrong-frequency receipt does not
clear the pending network, including when a late receipt is checked after a retry interval.

The legacy type-6 receipt confirms reception by the Core, not that its recording has reached durable
storage. Quartermaster retains the established `C5P1;ROLE=EXTERNAL;BANDS=6` capability and legacy
receipt format. These are checked against the
[v2.5.3 Core source](https://github.com/justcallmekoko/ESP32DualBandWardriver/tree/db98fed549079bb5f1e899e131bdcd75c553d3d0)
and [Pager reference](https://github.com/justcallmekoko/wifipineapplepager-payloads/blob/691a3ef6d565c258b52724160f1c3e3a4c89d1f8/library/user/reconnaissance/c5_wardriver_node/c5_pager_node.py).
Tests using protocol fixtures do not establish RF reception, pairing or saved delivery on a physical
Core. Those require a compatible adapter and the actual receiver firmware.

## Credits

JCMK node mode follows [justcallmekoko](https://github.com/justcallmekoko)'s [ESP32 Dual Band Wardriver](https://github.com/justcallmekoko/ESP32DualBandWardriver) and the Pager node in his [Hak5 Pager payloads](https://github.com/justcallmekoko/wifipineapplepager-payloads): Quartermaster says to the core what his Pager node says, so the core takes it as an external 6 GHz node. No code was copied from the payload. The JCMK logo on the Node tile belongs to justcallmekoko. See all [credits](license.md).

## On a DIY Raspberry Pi

Node mode works the same way on a Pi with a 6 GHz USB adapter. Choose **Node**, the last item of the menu, then **JCMK node**. It has its own layout on both HATs. **OK** starts it, and stops it once a core is picked. **K2** goes back. While the cores are listed, move to yours with the joystick and press **OK**, and **K3** offers **Stop node**. While the node is off, **K3** offers **New core**, which is **P** on the CardputerZero.

The square screens show one column. While the node scans, they show the state, the core, the counts and the 6 GHz channel. The 1.44inch screen has room for seven short lines, so a line that does not fit whole is left out.

| Waveshare 1.44inch LCD HAT | Waveshare 1.3inch LCD HAT |
| --- | --- |
| <img src="../screens/diy/128/jcmk.png" width="256" alt="JCMK Node on the 1.44inch HAT before the node is started: what to do, with the JCMK logo"> | <img src="../screens/diy/240/jcmk.png" width="240" alt="JCMK Node on the 1.3inch HAT before the node is started: what to do"> |
| <img src="../screens/diy/128/jcmk-pairing.png" width="256" alt="JCMK Node on the 1.44inch HAT listing two cores to pick from"> | <img src="../screens/diy/240/jcmk-pairing.png" width="240" alt="JCMK Node on the 1.3inch HAT listing two cores to pick from"> |
| <img src="../screens/diy/128/jcmk-node.png" width="256" alt="JCMK Node on the 1.44inch HAT while it scans: 96 networks heard on 6 GHz, 88 sent and 4 waiting"> | <img src="../screens/diy/240/jcmk-node.png" width="240" alt="JCMK Node on the 1.3inch HAT while it scans: 96 networks heard on 6 GHz, 88 sent and 4 waiting"> |
