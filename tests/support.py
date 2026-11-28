"""Shared helpers: the import path, a fake /sys tree, and a fake machine for whole runs."""

import io
import os
import re
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import stalescan  # noqa: E402

MiB = stalescan.MiB
DAY = stalescan.DAY


class TempDirTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="stalescan-test-")
        self.addCleanup(shutil.rmtree, self.tmp, True)


def identify_words(model, firmware, serial):
    """An ATA IDENTIFY DEVICE block as the kernel shows it in .../ata_device/devX.Y/id."""
    words = [0] * 256

    def put(first, count, text):
        text = text.ljust(count * 2)
        for i in range(count):
            words[first + i] = (ord(text[2 * i]) << 8) | ord(text[2 * i + 1])

    put(10, 10, serial)
    put(23, 4, firmware)
    put(27, 20, model)
    return "".join(f"{w:04x}" + (" " if (i + 1) % 8 else "\n") for i, w in enumerate(words))


class FakeSys:
    """A directory tree laid out like the parts of /sys that the drive detection reads.

    Devices live under devices/ as in the kernel, and class/block, dev/block and
    class/ata_device hold relative symlinks to them, so that realpath() leads
    from one to the other exactly as on a real system.
    """

    def __init__(self, base):
        self.base = base
        self.dirs = {}

    def path(self, rel):
        return os.path.join(self.base, rel)

    def write(self, rel, text):
        p = self.path(rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as f:
            f.write(text + "\n")

    def link(self, rel, target_rel):
        p = self.path(rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        os.symlink(os.path.relpath(self.path(target_rel), os.path.dirname(p)), p)

    def block(self, rel, name, numbers, sectors=1000, partition=None, rotational="0"):
        os.makedirs(self.path(rel), exist_ok=True)
        self.write(rel + "/size", str(sectors))
        self.write(rel + "/dev", numbers)
        self.write(rel + "/stat", "    1 0 0 0 0 0 0 0 0 0 0")
        if partition is None:
            self.write(rel + "/queue/rotational", rotational)
        else:
            self.write(rel + "/partition", str(partition))
        self.link(f"class/block/{name}", rel)
        self.link(f"dev/block/{numbers}", rel)
        self.dirs[name] = rel
        return rel

    def partition(self, disk, name, numbers, number, sectors=1000):
        return self.block(f"{self.dirs[disk]}/{name}", name, numbers, sectors, partition=number)

    def nvme(self, ctrl, name, numbers, model, firmware, serial, sectors=3907029168, temp="41850",
             pci="0000:02:00.0"):
        ctrl_dir = f"devices/pci0000:00/0000:00:06.0/{pci}/nvme/{ctrl}"
        self.write(ctrl_dir + "/model", model.ljust(40))
        self.write(ctrl_dir + "/firmware_rev", firmware.ljust(8))
        self.write(ctrl_dir + "/serial", serial)
        if temp is not None:
            self.write(ctrl_dir + "/hwmon2/temp1_input", temp)
        rel = self.block(f"{ctrl_dir}/{name}", name, numbers, sectors)
        self.link(rel + "/device", ctrl_dir)
        return rel

    def sata(self, port, name, numbers, scsi_model, scsi_rev, ata_model, ata_firmware, serial,
             sectors=1953525168, rotational="0"):
        port_dir = f"devices/pci0000:00/0000:00:17.0/ata{port}"
        scsi = f"{port_dir}/host{port - 1}/target{port - 1}:0:0/{port - 1}:0:0:0"
        self.write(scsi + "/vendor", "ATA     ")
        self.write(scsi + "/model", scsi_model.ljust(16))
        self.write(scsi + "/rev", scsi_rev)
        rel = self.block(f"{scsi}/block/{name}", name, numbers, sectors, rotational=rotational)
        self.link(rel + "/device", scsi)
        ident = f"{port_dir}/link{port}/dev{port}.0/ata_device/dev{port}.0"
        self.write(ident + "/id", identify_words(ata_model, ata_firmware, serial))
        self.link(f"class/ata_device/dev{port}.0", ident)
        return rel

    def usb(self, name, numbers, vendor, model, rev, sectors=1953525168):
        scsi = "devices/pci0000:00/0000:00:14.0/usb2/2-2/2-2.4/2-2.4:1.0/host11/target11:0:0/11:0:0:0"
        self.write(scsi + "/vendor", vendor.ljust(8))
        self.write(scsi + "/model", model.ljust(16))
        self.write(scsi + "/rev", rev)
        rel = self.block(f"{scsi}/block/{name}", name, numbers, sectors)
        self.link(rel + "/device", scsi)
        return rel

    def virtual(self, name, numbers, slaves, dm_uuid=None, dm_name=None, md_level=None):
        rel = self.block(f"devices/virtual/block/{name}", name, numbers)
        if dm_uuid is not None:
            self.write(rel + "/dm/uuid", dm_uuid)
            self.write(rel + "/dm/name", dm_name)
        if md_level is not None:
            self.write(rel + "/md/level", md_level)
        for slave in slaves:
            self.link(f"{rel}/slaves/{slave}", self.dirs[slave])
        return rel


class FakeProber:
    """Stands in for the O_DIRECT reads of a whole run, driven by the names of the files.

    A file named ...-slow reads at 15 MB/s every time, as aged data does;
    ...-flaky reads slowly once and fast afterwards, as when another program
    holds up one read; ...-cached comes back without the drive delivering
    anything; ...-stuck reads slowly from the drive once and from a cache
    afterwards, as on ZFS before 2.3, and is too small for a second piece;
    ...-compressed is stored compressed. Everything else reads at about
    1600 MB/s. With unmoved=True the drive's counters never move at all.
    """

    def __init__(self, nbytes, counters_work=True, unmoved=False):
        self.nbytes = nbytes
        self.counters_work = counters_work
        self.unmoved = unmoved
        self.reads = {}

    def read(self, candidate, nbytes=None, offset=0, far=False):
        nbytes = nbytes or self.nbytes
        name = os.path.basename(candidate.path)
        if name.endswith("-compressed"):
            return "compressed"
        if far and name.endswith("-stuck"):
            return "small"
        count = self.reads[name] = self.reads.get(name, 0) + 1
        index = int(re.search(r"-(\d+)", name).group(1))
        mbps = 1500 + 10 * (index % 20)
        if name.endswith("-slow") or (name.endswith(("-flaky", "-stuck")) and count == 1):
            mbps = 15
        cached = name.endswith("-cached") or (name.endswith("-stuck") and count > 1) or self.unmoved
        drive = None if not self.counters_work else (0 if cached else nbytes)
        return stalescan.Reading(candidate, nbytes, nbytes / mbps / 1e6, drive)


class FakeMachine(stalescan.Machine):
    """A machine whose drive, clock and file ages are made up, for runs over a real directory.

    The directory holds sparse files named "<age in days>d-<index>[-kind]".
    statx() gives each of them a birth time that age before now; with
    btime=False there is no birth time and the age comes from the mtime. A
    file of kind "rw" was modified two days after its birth.
    """

    def __init__(self, root, now=2_000_000_000.0, fstype="ext4", btime=True, counters_work=True,
                 options="rw,relatime", layers=("dm-crypt", "partition"), unmoved=False, hostname="secrethost42",
                 kernel="6.1.0-secrethost42"):
        super().__init__(sysroot=os.path.join(root, "no-sys"))
        self.root = root
        self._now = now
        self.fstype = fstype
        self.btime = btime
        self.counters_work = counters_work
        self.options = options
        self.layers = list(layers)
        self.unmoved = unmoved
        self._hostname = hostname
        self._kernel = kernel
        self.last_prober = None

    def now(self):
        return self._now

    def hostname(self):
        return self._hostname

    def kernel(self):
        return self._kernel

    def mountinfo(self):
        st = os.stat(self.root)
        return (f"36 1 {os.major(st.st_dev)}:{os.minor(st.st_dev)} / {self.root} {self.options}"
                f" shared:1 - {self.fstype} /dev/fake0 rw\n")

    def layout(self, mount):
        disk = stalescan.Disk("fake0", model="Example SSD 1TB", firmware="EXFW1.0", size=1_000_204_886_016,
                              transport="NVMe", temp_inputs=["unused"])
        return stalescan.Layout(mount.fstype, counters=["fake0"], disks=[disk], layers=list(self.layers),
                                private=["secretpool/home/alice", "luks-secret"])

    def temperature(self, disk):
        return 40 if disk.temp_start is None else 46

    def fill_percent(self, path):
        return 57

    def statx(self, path):
        name = os.path.basename(path)
        match = re.match(r"(\d+)d-", name)
        if not match:
            return None
        born = self._now - int(match.group(1)) * DAY
        mtime = born + 2 * DAY if name.endswith("-rw") else born
        return (born if self.btime else None), mtime

    def prober(self, counters, nbytes, noatime):
        self.last_prober = FakeProber(nbytes, self.counters_work, self.unmoved)
        return self.last_prober


def make_files(directory, spec):
    """Sparse files of 4 MiB: spec maps an age in days to a list of kinds ("" for a plain file)."""
    index = 0
    for age, kinds in spec.items():
        for kind in kinds:
            name = f"{age}d-{index}" + (f"-{kind}" if kind else "")
            with open(os.path.join(directory, name), "wb") as f:
                f.truncate(4 * MiB)
            index += 1


def run_main(argv, machine):
    out, err = io.StringIO(), io.StringIO()
    code = stalescan.main(argv, machine=machine, out=out, err=err)
    return code, out.getvalue(), err.getvalue()
