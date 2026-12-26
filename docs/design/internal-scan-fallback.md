# Internal Wi-Fi application scan fallback

With Monitor and Direct scans off, enabled USB radios and compatible native
nodes share their allowed frequencies. A successful ordinary internal scan no
longer reserves all of 2.4 GHz when controlled radios can cover those frequencies.
Two capable tri-band USB radios can therefore receive disjoint shares of 2.4,
5 and 6 GHz. Physical capabilities, current regulatory restrictions and saved
band choices still constrain each share. Learned popular channels retain the
existing preference for capable USB radios over nodes.

The internal Wi-Fi interface keeps its NetworkManager ownership, connection and
default route. Quartermaster cannot ask NetworkManager to scan a selected subset
of channels through its ordinary scan API. It therefore treats the internal
radio's enabled scope as indivisible:

- If controlled radios can cover the entire scope, they receive its channels.
  Internal application scans continue during preparation and handoff.
- Once the controlled shares have fresh complete USB sweep receipts or matching
  committed node receipts, the internal application scanner becomes idle.
  This skips the scan request and does not count a completed sweep.
- At the next internal scan boundary after a failed, stale or changed share,
  the ordinary internal scan resumes. A popular subset receipt cannot extend
  the validity of a complete USB share.
- If controlled radios cannot cover the entire internal scope, fresh ordinary
  internal scans retain that whole scope as fallback work. Its channels are
  excluded from controlled shares so a partial fallback is not falsely shown
  as a disjoint channel partition.

Startup and replacement handoffs may briefly overlap. The application does not
disconnect the internal connection, take an exclusive lease, change its channel,
disable background scanning, or prevent NetworkManager from making autonomous
scan requests. Disjoint scheduled application work is not a claim of globally
disjoint radio activity or guaranteed RF reception.

Shared status reports `internal_scan_paused_count` and
`internal_scan_fallback_count` for the current application policy, alongside
`internal_background_uncontrolled` when internal interfaces exist. The latter
remains true while the application's internal scan requests are paused.

A delayed duplicate native PLAN acknowledgement can arrive between two STATUS
reports. The host retains an already-confirmed committed receipt only until its
original deadline when the node manager explicitly identifies this ordering gap.
The pending acknowledgement cannot extend that deadline. A stopped or refused
node, an error, a changed request, identity, owner, plan or scope, or an expired
lease does not qualify. Wireless coordination keeps its existing receipt rules.
This is host-side bookkeeping and does not change the native or Scout wire
protocols.

Monitor and Direct modes keep their existing independent scan paths. This
fallback policy does not change either setting or extend managed channel-sharing
claims to those modes.

The NetworkManager wireless API documents `ssids` as the supported RequestScan
option: [NetworkManager Device.Wireless reference](https://networkmanager.dev/docs/api/latest/gdbus-org.freedesktop.NetworkManager.Device.Wireless.html).
