# Slow storage during a drive

A card can take from milliseconds to seconds to confirm a write, most of all while a finished 8 MiB part is
written to the same card. Rows used to be synchronized by whichever scan logged the first row after five
seconds, with the recording lock held. That scan, and every other source of observations, waited for the card.

## Synchronizing rows

One thread per drive looks every second for rows that are due. `WigleWriter.settle` takes the recording lock
only to flush the waiting rows to the system and note how much of the file that is, then waits for the card
without it. Rows go on being logged meanwhile. The five-second schedule is unchanged. If that thread falls
behind by another five seconds and no sync is under way, the next row synchronizes the file itself, as before.

What is known to be on disk is the length noted before the sync began, never what arrived during it. One sync
of a file runs at a time. Closing a file, and a checkpoint, wait for the one under way and then save what is
left; a checkpoint still reports success only after that.

Linux reports a failed write once. The writer therefore keeps the error: the next row, sync or close of that
file meets it too, whoever asked for the sync. The file is then given up as before, cut back to its last
confirmed length, and only rows still in it are counted. Rows accepted while a failing sync was under way are
lost with the others since the last successful one, and the storage warning is shown.

## Ending a part

With closest and furthest, a full part is flushed under the lock, so a full card is still noticed there, and
handed to the thread that finishes parts. That thread waits for the card and closes it. Until then it stays on
the five-second schedule. The headers and folder entry of the first file of a drive are still on disk before
the drive goes on. Those of later parts are put there by the disk thread, within about a second when the card
keeps up.

With full tracks, the scan that fills a part still closes it, once per 8 MiB.

## Work behind a drive

Python runs one thread at a time. Finishing a part examines tens of thousands of rows without ever waiting,
and a scan that wants to go on meanwhile waits up to five milliseconds each time. Finishing a part and saving a
summary now pause for half a millisecond after every 96 rows. A stop ends the pauses, because it waits for the
work.

A summary saved during a drive repeats the lines of every device already set aside. Their text is copied less
the private visit number, not parsed and built again. The final summary still counts log rows for each visit.

## Limits

The memory limits, rows, summary columns, scan timing, channels and alert order are unchanged. Final save time
and the size of a summary saved during a drive still grow with the drive. Tests and measurements used a delayed
sync and a throttled Linux disk, not a CardputerZero's card.
