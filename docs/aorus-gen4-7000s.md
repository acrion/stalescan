# Slow reads of old data on Phison E18 SSDs: two GIGABYTE AORUS Gen4 7000s measured

Stefan Zipproth ([acrion](https://github.com/acrion)), 27 November 2026, updated 23 December 2026

## Summary

- On two GIGABYTE AORUS Gen4 7000s 2TB (GP-AG70S2TB, controller Phison PS5018-E18, firmware EIFM31.3), data that has not been written for a few months is read many times slower than freshly written data. A single 128 KiB read then takes 10 to 30 ms instead of 0.3 to 0.7 ms, and whole files are read at 9 to 30 MiB/s instead of 1100 to 2400 MiB/s.
- Not all old files are impacted. The rate at which a file ages depends on its write pattern: files created during periods when many gigabytes were written simultaneously age the most severely.
- On the data drive, which was 90 % full with old data, the drive repeatedly failed to respond to write commands for over 30 seconds, resulting in damage to a virtual machine stored on it.
- Re-writing the data restores performance for a few weeks.
- The fix exists. Corsair released firmware EIFM31.7 for its drives with the same controller in July 2025: "Improved performance for handling of aged data blocks". Kingston and Sabrent also distribute updates, and according to Tom's Hardware so does Seagate. GIGABYTE offers no firmware newer than EIFM31.3 for this drive, and when questioned about a future update, it did not say. Phison, which makes the controller, sent a statement; it is quoted below.
- Three other owners have run the check on thirteen more drive models. Two Seagate FireCuda with the same controller read files up to 15 months old at 842 MB/s or more. A Crucial P3, with another controller of Phison's and QLC flash, is the one that reads old data far slower than fresh data: a fresh file at 2.3 GB/s, files older than 200 days at 0.1 to 0.9 GB/s. Whether for the same reason, its lists cannot say.
- Below are the measurements, a one-line check for your own drive under Linux, what other owners measured with it, the cure, and my correspondence with GIGABYTE.

## The drives

Both drives were part of a complete PC bought in September 2022, and both operate under firmware EIFM31.3. One drive holds the operating system (Linux on ZFS), while the other holds data (btrfs until 20 November 2026, ZFS thereafter). GIGABYTE advertises the drive with sequential read speeds reaching up to 7000 MB/s and grants a warranty covering five years or 1400 TBW, whichever comes first.

SMART reveals no anomalies on either drive: no critical warning, no media errors, 100 % available spare, 11 % and 20 % "Percentage Used" following 100 TB and 178 TB written.

## What happens

### Whole files

On 26 November 2026 I examined each file on the system drive's `/home` that meets the criteria of being at least 256 MiB in size, written once and never changed, and aged between 12 and 36 weeks: I read the initial 256 MiB in pieces of 1 MiB, using `O_DIRECT`, ensuring the page cache remains uninvolved.

| Files | Count | Slowest | Median | Fastest | Below 30 MiB/s |
|---|---|---|---|---|---|
| not written since they were created | 116 | 9.0 MiB/s | 700 MiB/s | 1845 MiB/s | 25 |
| rewritten in the five days before | 21 | 1095 MiB/s | 1783 MiB/s | 2434 MiB/s | 0 |

Both groups share the same age range. The second group differs solely in that a rolling rewrite (see "The cure") had written its blocks again shortly before.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../data/nvme0-whole-files-2026-11-26-dark.svg">
  <img alt="Scatter plot of read speed versus the age of the data. The 116 files that were never written again spread from 9 to 1845 MiB/s, whereas the 21 files that were rewritten fall between 1095 and 2434 MiB/s." src="../data/nvme0-whole-files-2026-11-26-light.svg">
</picture>

### Single reads by the age of the data

These probes read files that were written once and never changed, taking one whole 128 KiB record per read, again using `O_DIRECT`, and organize the reads according to the age of the data.

System drive, 20 November 2026 (1628 files, approximately 27,000 reads):

- For up to eight weeks of age, no read exceeded 10 ms, with the exception of one file. Reads measuring between 2 and 10 ms begin appearing from five weeks onward.
- The first slow batch of files is 58 days old: 9 % of its reads surpassed 10 ms. The subsequent batch is 73 days old: 47 %.
- At ten to eleven weeks, 15 % of all reads exceeded 10 ms. In the older weeks, the proportion ranges between 0 and 23 %.

Data drive, 20 November 2026, before its reconstruction:

- Data up to 13 weeks old was never slow. Starting at 14 weeks, individual files are slow.
- Among the data written in 2023 or earlier, between 56 and 100 % of the reads took longer than 10 ms.

The data drive kept its data speed for approximately six weeks more and operates around 10 °C cooler than the system drive. I take the temperature at which the data is stored as the probable cause, implying that the slowdown may begin earlier during summer months.

### How the data was written matters

On the system drive, I evaluated files ranging from 8 to 36 weeks old based on the amount of data written during the same clock hour they were created. For reads originating from files written in an hour exceeding 10 GiB, between 17 and 22 % required more than 10 ms. For files written in an hour with under 1 GiB, the figure was 0.5 %. I do not know the underlying mechanism. Writes that bypass the drive's SLC cache, or the temperature during cell programming, could be contributing factors. A restore from a backup or a large copy constitutes precisely such a bulk write.

It is wrong to say that every old file exhibits slowness. Among the old files located on the system drive, one fifth read at less than 30 MiB/s and nearly one third at less than 100 MiB/s, whereas the remainder performed quickly. Therefore, a check that reads only a few old files may miss the fault.

### Stalls

From 5 to 19 November 2026, the data drive failed to respond to 53 I/O commands within 30 seconds, 52 of those being writes, and the Linux kernel aborted each one:

```
nvme nvme1: I/O tag 768 (9300) opcode 0x1 (Write) QID 3 timeout, aborting req_op:WRITE(1) size:114688
```

At that time, the drive was 90 % full, with almost all space occupied by old data, and a virtual machine stored on it was found to be damaged. The system drive has never exhibited such behaviour. I cannot prove that the stalls stem from the same cause as the slow reads. Since the drive was rebuilt on 20 November 2026 and every piece of its data was written anew, no stall has occurred.

## Check your own drive (Linux)

This line reads the first 32 MiB of 40 randomly selected files, each at least 32 MiB in size, from your home directory, bypassing the page cache, and prints the age of each file's data alongside its read speed. It changes nothing and needs no root privileges. To test a different drive, replace `~` with its mount point. Execute it using bash or zsh.

```bash
n=$(date +%s); find ~ -xdev -type f -size +32M -print0 2>/dev/null | shuf -z -n 40 | while IFS= read -r -d '' f; do set -- $(stat -c '%W %Y' -- "$f"); r=$(LC_ALL=C dd if="$f" of=/dev/null bs=1M count=32 iflag=direct 2>&1 | awk '/copied/ {printf "%6.0f MB/s", $1/$(NF-3)/1e6}'); printf '%5d days %s\n' $(( (n - ($1 > $2 ? $1 : $2)) / 86400 )) "${r:-  read failed}"; done | sort -n
```

Which drive and firmware you are using: `lsblk -d -o NAME,MODEL,REV`

On a healthy drive, every line exhibits a similar speed. If files older than a few weeks read at a small fraction of the speed of the young ones, the drive has the fault. Run it twice: a single slow line might also come from another program that uses the drive simultaneously.

This is the output it produces on the system drive described here, on 27 November 2026, after the rolling rewrite had already refreshed roughly a fifth of the old data:

```
    0 days   1689 MB/s
    7 days   1632 MB/s
   13 days   1726 MB/s
   13 days   1892 MB/s
   13 days   2107 MB/s
   13 days   2443 MB/s
   20 days    434 MB/s
   20 days   1524 MB/s
   23 days   1360 MB/s
   63 days   1711 MB/s
   64 days    611 MB/s
   65 days     82 MB/s
   65 days   1913 MB/s
   65 days   1963 MB/s
   80 days   3378 MB/s
   82 days   1536 MB/s
   93 days      9 MB/s
   93 days     51 MB/s
   93 days     60 MB/s
   95 days   2254 MB/s
   97 days   1552 MB/s
  111 days   1621 MB/s
  150 days     10 MB/s
  150 days     10 MB/s
  150 days     18 MB/s
  150 days     19 MB/s
  150 days     34 MB/s
  150 days     43 MB/s
  150 days     44 MB/s
  150 days   1486 MB/s
  150 days   1568 MB/s
  150 days   1586 MB/s
  150 days   1719 MB/s
  165 days     51 MB/s
  165 days   1541 MB/s
  241 days    655 MB/s
  241 days    989 MB/s
  241 days   1523 MB/s
  241 days   1831 MB/s
  246 days     15 MB/s
```

As the age of the data, the line takes the timestamp when the file was created on this filesystem, or the time of its most recent modification if that is later. Thus, a file restored with its original timestamps is considered young, which is correct. What the line cannot see: data that was rewritten beneath the filesystem (by a balance, by `zfs rewrite`, or by the drive itself) is treated as old yet reads fast, and a file that was modified only partially is considered young. On ZFS, a file still present in the ARC reads fast, in part even with `O_DIRECT`; before 2.3, ZFS ignores the flag altogether.

## What other owners measured

Three owners have run the line above on thirteen other drive models and posted the output in the [topic at Level1Techs](https://forum.level1techs.com/t/261286). All three agreed to have their results shown here.

| Drive | Interface, controller, memory | Firmware | Filesystem | Files | Age of the data | Read speed | Measured by |
|---|---|---|---|---|---|---|---|
| Seagate FireCuda 530R 1TB (ZP1000GM30063), in a system limited to PCIe 3.0 | NVMe, Phison E18, TLC | SU6SX030 | ext4 | 40 | 65 to 459 days | 842 to 2002 MB/s | [remixedcat](https://forum.level1techs.com/t/261286/2) |
| Seagate FireCuda 530 500GB (ZP500GM30023) | NVMe, Phison E18, TLC | SU6SM100 | ext4 | 40 | 2 to 367 days | 896 to 2395 MB/s | [remixedcat](https://forum.level1techs.com/t/261286/2) |
| Crucial P3 4TB (CT4000P3SSD8), on 7 December | NVMe, Phison E21T, QLC | P9CR30A | ZFS on one disk | 40 | 58 to 1129 days | 66 to 174 MB/s | [homeserver78](https://forum.level1techs.com/t/261286/4) |
| the same drive on 16 December |  |  |  | 40 | one fresh file; 39 files of 211 to 1139 days | 2171 MB/s; 101 to 877 MB/s | [homeserver78](https://forum.level1techs.com/t/261286/17) |
| Intel D3-S4510 1.92TB (SSDSC2KB019T8) | SATA, TLC | XCV10165 | ext4 | 40 | 77 to 513 days | 316 to 392 MB/s | [homeserver78](https://forum.level1techs.com/t/261286/4) |
| Intel P4610 6.4TB with Oracle's firmware (7361456_ICRPC2DD2ORA6.4T) | NVMe, TLC | VDV1RL04 | ZFS on one disk | 40 | 1 to 371 days | 1173 to 1614 MB/s | [homeserver78](https://forum.level1techs.com/t/261286/17) |
| Samsung 990 PRO 1TB | NVMe, TLC | 3B2QJXD7 | ext4 | 40 | 13 to 1159 days | 1060 to 2693 MB/s, and one file at 7961 | [mattlach](https://forum.level1techs.com/t/261286/18) |
| Samsung 980 PRO 1TB, two as a ZFS mirror | NVMe, TLC | 5B2QGXA7 | ZFS | 40 | 0 to 1909 days | 985 to 2788 MB/s | [mattlach](https://forum.level1techs.com/t/261286/22) |
| Samsung 850 PRO 512GB | SATA, MLC | EXM04B6Q | ext4 | 40 | 39 files of 63 to 136 days; one of 933 days | 463 to 506 MB/s; 270 MB/s | [mattlach](https://forum.level1techs.com/t/261286/19) |
| Toshiba PX04SHB020 200GB, four as two ZFS mirrors | SAS, MLC | AM04 | ZFS | 40 | 18 files of 0 to 9 days; 22 of 81 to 162 days | 955 to 1646 MB/s; 589 to 1221 MB/s, and one file at 3861 | [mattlach](https://forum.level1techs.com/t/261286/22) |
| Intel Optane DC P5800X 400GB | NVMe, 3D XPoint (no flash) | 2.0.0 | ext4 | 40 | 0 to 1128 days | 4140 to 4598 MB/s, and one file at 8778 | [mattlach](https://forum.level1techs.com/t/261286/12) |
| Intel Optane 905P 960GB | NVMe, 3D XPoint (no flash) | E2010650 | XFS | 13 | 5 to 220 days | 2188 to 2357 MB/s | [mattlach](https://forum.level1techs.com/t/261286/12) |
| Intel Optane 800P 118GB | NVMe, 3D XPoint (no flash) | K4110410 | ext4 | 8 | 0 to 504 days | 1167 to 1259 MB/s | [mattlach](https://forum.level1techs.com/t/261286/16) |
| Intel Optane Memory M10 64GB, two as a ZFS mirror | NVMe, 3D XPoint (no flash) | K4110440 | ZFS | 6 | 152 to 766 days | 1982 to 2789 MB/s | [mattlach](https://forum.level1techs.com/t/261286/15) |

The two FireCuda have the controller of the drives measured here, and they show no sign of the fault: no file reads below 842 MB/s. On the 530R, 20 of the 40 files are 459 days old, and on the 530, 37 are 367 days old. That fits what their owner reports, a home directory restored from a backup after the system was installed: data from one large write, the kind that aged worst on my drives. The firmware of both was updated right after the installation (the drives came with SU6SX020 and SU6SM001), and most of the data was written after that. Seagate shows firmware and its release notes only once a serial number is entered, so I could not read what these updates change. Tom's Hardware says in its review of the 530R that Seagate's newer firmware fixes the E18's bug with old data; Seagate's line in the table of fixes below rests on that and on one owner's report. The lists also cannot say whether the firmware the drives came with had the fault. The 530R sits in a system that is limited to PCIe 3.0, which probably keeps it near 2000 MB/s.

The Crucial P3 is the one other drive on which old data reads many times slower than fresh data. Its controller is another one of Phison's, the PS5021-E21T, and its flash is QLC. On 16 December a fresh file of 4 GiB read at 2.3 GB/s, and the one file of that day in the list at 2171 MB/s, while the 39 files of 211 to 1139 days read at 101 to 877 MB/s. On 7 December no file of that drive read faster than 174 MB/s, the youngest, of 58 days, included. The fresh file was written with `oflag=direct`, as its owner confirmed, so it should not have come from memory (on OpenZFS 2.4.5 I measured that such a file is read from the drive entirely), and the caveat on ZFS at the end of this section hardly applies to it. Whether the cause is the same as on my drives, the lists cannot say.

What seems to differ from my drives is that the speed of old data changes on the P3. The first list was taken five days after a ZFS scrub, which reads all data, and the second sixteen hours after one; the two hold different files, picked at random each time, so this is no comparison file by file. The owner has followed the drive since it was new, in [a thread at ServeTheHome](https://forums.servethehome.com/index.php?threads/slowdown-over-time-of-crucial-p3-ssd-vs-intel-p4610.43230/): the weekly scrub of the same data fell from 552 MB/s to 343 MB/s within eight weeks, from December 2023 to February 2024, and by October 2026 it ran at 200 to 250 MiB/s. He takes that, and a "Percentage Used" of 1 % after less than one full drive write, as signs that the drive rewrites data by itself once it reads slowly enough. On my drives reading alone has not helped: a scrub reads every block once a month, and the slow files were still slow on the evening after one.

Most of the other lists show how a drive without the fault looks. The two Intel drives for data centres show no slowdown with age, the SATA one up to 513 days and the P4610 up to 371. The Samsung 990 PRO has files more than three years old, and the four oldest read at 2185 to 2424 MB/s, like the young ones. The pair of Samsung 980 PRO has files up to 1909 days old, more than five years, and the four oldest read at 2567 to 2671 MB/s. This list was taken across all datasets of the pool (the line without `-xdev`) and replaces a first one of ten files that reached back five months only; their owner read every dataset by itself as well and found little or no relation between age and speed. The list of the Toshiba drives was taken the same way and still reaches back 162 days only. In it the 22 files of 81 to 162 days read at 589 to 1221 MB/s, one at 3861, and the 18 files of the last nine days at 955 to 1646 (the first list, from the top dataset alone, had files of 59 to 161 days at 1064 to 1802 MB/s). Their owner suspects that ZFS adds variables of its own, and the caveat at the end of this section applies to the young files, so this is not enough to tell. On the Samsung 850 PRO the one old file, of 933 days, reads at 270 MB/s where the 39 young ones read at 463 to 506; one file is not enough to tell.

Four of the models are Intel Optane, which keeps its data in 3D XPoint and not in flash cells. They are a control for the method: flat at every age, up to 1128 days.

Six of the lists come from ZFS. On ZFS a file that was written a short while ago in the ordinary way can come from memory in part, even with `O_DIRECT`. That can make a young file look faster than the drive is, and it cannot make an old file look slow.

The lists are in [`data/other-drives-2026-12.tsv`](../data/other-drives-2026-12.tsv), one line per file.

## The cure: write the data again

Data that gets rewritten reads fast again, but only for weeks: on the system drive, the first data slowed down after eight weeks. Since 21 November 2026, I rewrite all data from both drives in hourly slices, ensuring each block is written once every four weeks (using ZFS with `zfs rewrite`, OpenZFS 2.4). This results in approximately 19 TB of additional writes per drive annually, and that costs warranty life: the warranty ends at 1400 TBW. On alternative filesystems, copying a file and replacing the original with the copy achieves the same outcome, yet it breaks hard links and shared extents and doubles the space a file takes in snapshots. Under Windows, utilities like DiskFresh perform this task.

This serves as a workaround rather than a definitive fix: it must remain active for the duration that the drive is in use.

## The fix: firmware

The controller and firmware for these drives come from Phison, which supplies the identical firmware line to several SSD brands. Four of them have released firmware updates for it, Seagate according to Tom's Hardware:

| Brand | Drives | Firmware | Released | What the release note says |
|---|---|---|---|---|
| Kingston | KC3000, FURY Renegade | EIFK31.7 | 8 July 2024 | "Improved decoding flow to prevent excessive latency found on certain platforms" |
| Corsair | MP600 PRO, PRO XT, PRO LPX, PRO NH | EIFM31.7 | 24 July 2025 | "Improved performance for handling of aged data blocks. This addresses slow performance sometimes observed for files that have not been accessed in a long time." and "This update only applies to drives with existing version 3x.x." |
| Sabrent | Rocket 4 Plus, certain batches | R4PB47.5 | from October 2025, available upon request via its support, Windows only | "optimizing the static data refresh algorithm" (Sabrent's support in its forum) |
| Seagate | FireCuda 530 (an owner's report); the review, which is of the 530R, names no model | not named in the review; SU6SM005 for the 530 according to an owner | not stated | no public note from Seagate. "fixed in newer firmware offered by some manufacturers, including Seagate" (Tom's Hardware, review of the FireCuda 530R, 25 March 2026) |
| GIGABYTE | AORUS Gen4 7000s 2TB | none newer than EIFM31.3 | – | – |

Corsair's note details the exact issue mentioned above, and it pertains specifically to version 3x.x, which includes EIFM31.3. Kingston's note addresses only latency in general terms. Seagate has no note of its own that anyone can read: it shows firmware and release notes only once a serial number is entered. [Tom's Hardware](https://www.tomshardware.com/pc-components/ssds/seagate-firecuda-530r-2tb-ssd-review), in its review of the FireCuda 530R of 25 March 2026, describes "Phison's E18 stale data read bug", read latency that could sometimes spike on older data, treats it as an issue of Phison's controller, and says it is fixed in newer firmware that Seagate offers. It names neither a model nor a version. The owner of a FireCuda 530 [reported in March 2024](https://hull.au/blog/seagate-530-ssd-read-performance/) that files he had not read for a while had become very slow; after the update to SU6SM005 he filled the drive again, left the files there for months, and then they read fast. The two FireCuda in the lists above run SU6SM100 and SU6SX030 and read their old files at 842 MB/s or more. Firmware updates are tied to each brand's respective drives, meaning the owner of a GIGABYTE drive cannot install Corsair's build through any supported method.

The sole software GIGABYTE offers for this drive is the SSD Toolbox for Windows. As far as I can tell based on its files, it does not retrieve updates online: instead, it compares the drive's firmware against a table included within the application (`FirmwareModules.xml`). The Toolbox describes its own update function the same way: it installs "the latest firmware available with this version of the Toolbox". For this controller, the table contains a single entry, from EIFM21.1 to EIFM21.2. Consequently, a drive running EIFM31.x is not offered an update, whatever firmware GIGABYTE may have.

That was so in version B26.0305.1 from 18 March 2026, the current one when I wrote to GIGABYTE, and it is so in B26.1207.1, which has replaced it on the support page in December 2026: the table is the same file in both, byte for byte.

Anyone can check this in two minutes without installing anything, and for any later version as well. The download is a zip with an installer in it, and `7z` unpacks both:

```bash
7z x ssd_utility_ssd-tool-box_B26.1207.1.zip
7z x -otoolbox SSDToolBox_B26.1207.1.exe
grep EIFM toolbox/FirmwareModules/FirmwareModules.xml
sha256sum toolbox/FirmwareModules/FirmwareModules.xml
```

The third command prints the three lines of that one entry, and the fourth `b026f78b9de43f0f202147f4e8063f94ab7044edecbbf37d21495a3f7d2781f4` for both versions. On Windows, 7-Zip opens the zip and the installer the same way. Both downloads are archived as GIGABYTE served them: [B26.0305.1](https://web.archive.org/web/20260828073927/https://download.gigabyte.com/FileList/Utility/ssd_utility_ssd-tool-box_B26.0305.1.zip) and [B26.1207.1](https://web.archive.org/web/20261216083253/https://download.gigabyte.com/FileList/Utility/ssd_utility_ssd-tool-box_B26.1207.1.zip).

To see what an update does to data that is already slow, I have kept 35 files on the system drive out of the rewrite since 2 December 2026: 18 that read slowly, one that is beginning to, and 16 fast ones of the same age as controls. Each was read twice in pieces of 1 MiB, and 1532 of the 1558 slow pieces were slow again the second time. If a firmware update for this drive appears, I will read these files before and after it, without writing them again, and publish the result here.

## What GIGABYTE answered

I reached out to GIGABYTE's support on three occasions, spanning from 20 to 26 November 2026. The complete correspondence can be found in [gigabyte-support.md](gigabyte-support.md).

- 20 November: Is there a firmware update newer than EIFM31.3, or is one planned? The answer: install the SSD Toolbox; if it finds no update, then none exists.
- 24 November: The Toolbox fails to locate one, as its table lacks an entry for EIFM31.x. The answer: if the Toolbox detects no update, there is currently no newer firmware available.
- 26 November: Will GIGABYTE release EIFM31.7 or a later version for this drive, and when? If not, will it replace the drives under warranty? The reply from 27 November: a newer firmware "will be made available through the SSD Toolbox or published directly on the official website under the product's support page" if it becomes available, and warranty questions are handled by the original seller.

So GIGABYTE did not specify if it will release the fix, or when.

On 27 November I asked the vendor of the PC, to whom GIGABYTE refers for the warranty, to obtain the corrected firmware from GIGABYTE or, failing that, a replacement by drives that do not have the fault. On 16 December the vendor passed on GIGABYTE's answer to its request for a firmware: it wants the drive sent in under an RMA. About a firmware it said nothing.

I have not sent the drives in. This is not a fault of one unit: a replacement on EIFM31.3 would show it again within a few months. And a drive that I have wiped for shipping holds no data of that age, so it would most likely pass a standard test. GIGABYTE can see the fault on a unit of its own, with the check above. I have asked the vendor to put the question to it again, whether and when it will release a corrected firmware, and what my drives would show that its own units and the measurements here cannot, together with my offer to test any firmware for this drive, released or not, on the 35 files described above. I do not know whether that has reached GIGABYTE.

## What Phison answered

The controller and its firmware come from Phison, so on 1 December 2026 I put three questions to its press contacts: whether the improvement for aged data blocks in EIFM31.7 is a change by Phison that is available to all brands using the PS5018-E18, whether it applies to drives running EIFM31.3, and whether data that is already slow reads fast again after the update or has to be rewritten once. Phison replied on 4 December 2026 with this statement:

> “At Phison, we are deeply committed to supporting consumers throughout the entire lifecycle of their products. Our dedication extends beyond delivering high-quality SSD solutions to providing ongoing after-sales support and continuous firmware development designed to further enhance performance, reliability, and the overall user experience.
>
> We remain firmly committed to the consumer market and to working closely with our partners to deliver products and solutions that meet the evolving needs of users. We sincerely thank everyone who chooses SSDs powered by Phison technology. Your trust and support mean a great deal to us, and we always welcome and value your feedback as we continue working to make our products and technologies even better.”

## Sources

- Corsair, release notes for EIFM31.7 targeting the MP600 PRO: <https://www.corsair.com/us/en/explorer/release-notes/ssd-firmware/mp600-pro-eifm317/> ([archived 4 February 2026](https://web.archive.org/web/20260204002207/https://www.corsair.com/us/en/explorer/release-notes/ssd-firmware/mp600-pro-eifm317/))
- Kingston, release notes for EIFK31.7: <https://media.kingston.com/support/downloads/SKC3000_SFYR_EIFK31.7_RN.pdf> ([archived 11 April 2025](https://web.archive.org/web/20250411173902/https://media.kingston.com/support/downloads/SKC3000_SFYR_EIFK31.7_RN.pdf))
- Sabrent forum, "SB-RKT4P-4TB slower read speeds in Linux over time": <https://sabrent.com/community/xenforum/topic/202658/sb-rkt4p-4tb-slower-read-speeds-in-linux-over-time>
- GIGABYTE, technical details for the GP-AG70S2TB ([archived 17 July 2026](https://web.archive.org/web/20260717135624/https://www.gigabyte.com/SSD/AORUS-Gen4-7000s-SSD-2TB/sp)) and its official support page: <https://www.gigabyte.com/SSD/AORUS-Gen4-7000s-SSD-2TB/support> ([archived 16 December 2026](https://web.archive.org/web/20261216083401/https://www.gigabyte.com/SSD/AORUS-Gen4-7000s-SSD-2TB/support), with SSD Toolbox B26.1207.1 among its downloads)
- Tom's Hardware, "Seagate FireCuda 530R 2TB SSD Review", 25 March 2026: <https://www.tomshardware.com/pc-components/ssds/seagate-firecuda-530r-2tb-ssd-review> ([archived 14 May 2026](https://web.archive.org/web/20260514050951/https://www.tomshardware.com/pc-components/ssds/seagate-firecuda-530r-2tb-ssd-review))
- An owner's report on the Seagate FireCuda 530, "Seagate FireCuda 530 SSD Read Performance Woes", 2 March 2024: <https://hull.au/blog/seagate-530-ssd-read-performance/> ([archived 4 October 2025](https://web.archive.org/web/20251004093823/https://hull.au/blog/seagate-530-ssd-read-performance/))
- Other owners: Corsair forum, "MP600 Pro XT 2TB extremely slow reads on old files" (December 2022, an MP600 PRO XT running EIFM31.3): <https://forum.corsair.com/forums/topic/181999-mp600-pro-xt-2tb-extremely-slow-reads-on-old-files/>; Level1Techs, "SSD data retention": <https://forum.level1techs.com/t/ssd-data-retention/205692>, and the topic with the lists shown under "What other owners measured": <https://forum.level1techs.com/t/261286>; ServeTheHome, "Slowdown over time of Crucial P3 SSD (vs Intel P4610)", the thread of the P3's owner: <https://forums.servethehome.com/index.php?threads/slowdown-over-time-of-crucial-p3-ssd-vs-intel-p4610.43230/>

## Data

The data resides in [`data/`](../data/), without including file names: `nvme0-whole-files-2026-11-26.tsv` (the table "Whole files") and `nvme0-single-reads-2026-11-20.tsv` (one line per file: age of its data in days, size, bytes written during the same clock hour, number of reads, median and maximum latency, reads exceeding 2 ms and exceeding 10 ms). `other-drives-2026-12.tsv` holds the lists of the other owners (one line per file: drive, model, firmware, filesystem, age of the data in days, read speed in MB/s, and the post it comes from).

Corrections and measurements of other drives are welcome as issues within this repository.
