#!/usr/bin/env python3
"""stalescan: does this drive read old data much more slowly than fresh data?

Some SSDs read data that has not been written for weeks or months many times
more slowly than data written recently. stalescan reads the first few MiB of a
sample of files on one filesystem with O_DIRECT, groups the read speeds by the
age of the data, and compares every age group with the youngest one.

The age of a file's data is the later of its birth time and its modification
time: a copy that kept the original timestamps was written when it was copied.
Only files written in one go count (modified at most a day after their birth),
since a file changed in place later mixes old and new blocks under one date.
Where the filesystem has no birth times, every file counts.

stalescan runs without root and writes nothing to the drive it checks. On a
filesystem that updates access times it opens files and directories with
O_NOATIME and leaves out those the caller does not own. Every read is checked
against the read counters of the block devices beneath the filesystem, so
reads that a cache served (the ZFS ARC, or the page cache after a silent
fallback from O_DIRECT) are recognised and left out.

Files that the filesystem stores compressed to less than half their size are
left out, since the drive delivers less than they hold, and so is a filesystem
whose reads cannot be checked this way.

Exit status: 0 no sign of the fault, 1 old data reads much more slowly than
fresh data, 2 error, 3 no verdict possible.
"""

from __future__ import annotations

import argparse
import ctypes
import errno
import fcntl
import glob
import mmap
import os
import platform
import random
import re
import shutil
import socket
import stat
import statistics
import struct
import subprocess
import sys
import textwrap
import time
import traceback
from dataclasses import dataclass, field

__version__ = "0.1.0"
REPORT_FORMAT = 1

HEALTHY, AFFECTED, ERROR, NO_VERDICT = 0, 1, 2, 3

MiB = 1 << 20
DAY = 86400.0
CHUNK = MiB
SETTLE_SECONDS = 600
WRITE_ONCE_SLACK = DAY
SLOW_FACTOR = 5
CACHED_FRACTION = 8
MIN_REFERENCE = 8
OLD_DAYS = 91
MIN_OLD = 20
BUSY_PERCENT = 10
GROUP_PERCENT = 10
GROUP_SLOW = 3
POOLED_PERCENT = 5
POOLED_SLOW = 5
CONTRAST = 3
WIDTH = 78
FS_IOC_FIEMAP = 0xC020660B
FIEMAP_EXTENT_ENCODED = 0x8
CACHING_FS = frozenset({"zfs", "btrfs", "bcachefs"})

GROUPS = (
    ("< 2 weeks", "0-2w", 14),
    ("2-4 weeks", "2-4w", 28),
    ("4-8 weeks", "4-8w", 56),
    ("8-13 weeks", "8-13w", 91),
    ("3-6 months", "3-6m", 183),
    ("6-12 months", "6-12m", 365),
    ("1-2 years", "1-2y", 730),
    ("> 2 years", "2y+", float("inf")),
)

NETWORK_FS = frozenset(
    "nfs nfs4 cifs smb3 smbfs 9p ceph glusterfs afs lustre beegfs gpfs ncpfs virtiofs coda orangefs".split())
NETWORK_FUSE = frozenset("sshfs rclone s3fs davfs2 gvfsd-fuse curlftpfs gcsfuse goofys".split())
MEMORY_FS = frozenset("tmpfs ramfs devtmpfs proc sysfs".split())


def group_of(age_days):
    """Index of the age group for data that is age_days old."""
    for i, (_, _, upper) in enumerate(GROUPS):
        if age_days < upper:
            return i
    return len(GROUPS) - 1


@dataclass
class Mount:
    mount_id: int
    major: int
    minor: int
    mountpoint: str
    options: frozenset
    fstype: str
    source: str


_OCTAL = re.compile(r"\\([0-7]{3})")


def _unescape(text):
    return _OCTAL.sub(lambda m: chr(int(m.group(1), 8)), text)


def parse_mountinfo(text):
    """The mounts listed in the text of /proc/self/mountinfo."""
    mounts = []
    for line in text.splitlines():
        parts = line.split(" ")
        try:
            sep = parts.index("-", 6)
            major, minor = parts[2].split(":")
            mounts.append(Mount(int(parts[0]), int(major), int(minor), _unescape(parts[4]),
                                frozenset(parts[5].split(",")), _unescape(parts[sep + 1]),
                                _unescape(parts[sep + 2])))
        except (ValueError, IndexError):
            continue
    return mounts


def is_under(path, top):
    """Whether path is top or lies below it (both absolute and normalised)."""
    return top == "/" or path == top or path.startswith(top.rstrip("/") + "/")


def find_mount(mounts, path, dev):
    """The mount that holds path, whose stat() reported the device number dev.

    Among the mounts whose mount point contains path, one with the same device
    number wins; a btrfs subvolume that is not mounted by itself has a device
    number of its own, and then the deepest mount point decides. Of mounts at
    the same point the last one listed is the visible one.
    """
    containing = [m for m in mounts if is_under(path, m.mountpoint)]
    same = [m for m in containing if (m.major, m.minor) == (os.major(dev), os.minor(dev))]
    best = None
    for m in same or containing:
        if best is None or len(m.mountpoint) >= len(best.mountpoint):
            best = m
    return best


def atime_policy(options):
    """(files, directories): whether reading them would update their access time."""
    if "ro" in options or "noatime" in options:
        return False, False
    return True, "nodiratime" not in options


def is_fuse(fstype):
    return fstype in ("fuse", "fuseblk") or fstype.startswith("fuse.")


def unsuitable(fstype):
    """Why a filesystem of this type cannot tell anything about a drive, or None."""
    if fstype in NETWORK_FS or (fstype.startswith("fuse.") and fstype[5:] in NETWORK_FUSE):
        return "a network filesystem, so its speed is that of the network"
    if fstype in MEMORY_FS:
        return "held in memory, not on a drive"
    if fstype == "overlay":
        return "an overlay; check the filesystem that holds its layers instead"
    return None


@dataclass
class Disk:
    name: str
    model: str = ""
    firmware: str = ""
    size: int = 0
    transport: str = "unknown"
    rotational: bool = False
    temp_inputs: list = field(default_factory=list)
    temp_start: int | None = None
    temp_end: int | None = None


@dataclass
class Layout:
    fstype: str
    version: str = ""
    counters: list = field(default_factory=list)
    disks: list = field(default_factory=list)
    layers: list = field(default_factory=list)
    notes: list = field(default_factory=list)
    fill: int | None = None
    private: list = field(default_factory=list)


def parse_version(text):
    """(2, 4, 4) for "2.4.4-1"; () if text holds no number."""
    return tuple(int(x) for x in re.findall(r"\d+", text)[:3])


def parse_zpool_list(text):
    """(data devices, cache devices, percent full) from `zpool list -vHPp POOL`.

    In this scripted output a device line starts with a tab and the name, the
    pool line holds tabs between its fields, and the headers of the device
    classes (dedup, special, logs, cache, spare) are padded with spaces only,
    so a pool may even be called "cache". Devices are full paths (-P), and the
    pool line holds exact sizes (-p).
    """
    data, cache, fill, section = [], [], None, ""
    for line in text.splitlines():
        if not line.strip():
            continue
        if line.startswith("\t"):
            name = line.split("\t")[1]
            if name.startswith("/"):
                if section in ("", "dedup", "special"):
                    data.append(name)
                elif section == "cache":
                    cache.append(name)
            continue
        if "\t" not in line:
            section = line.split()[0]
        elif fill is None:
            fields = line.split("\t")
            try:
                size, alloc = int(fields[1]), int(fields[2])
                fill = round(100 * alloc / size) if size else None
            except (IndexError, ValueError):
                pass
    return data, cache, fill


def parse_ata_identify(text):
    """(model, firmware) from the hex words of an ATA IDENTIFY DEVICE block.

    The kernel shows the block as 256 words of four hex digits. Each word of
    an ATA string holds two characters, the first in the high byte. The serial
    number (words 10 to 19) is never decoded.
    """
    words = [int(w, 16) for w in text.split() if re.fullmatch(r"[0-9a-fA-F]{4}", w)]
    if len(words) < 47:
        return None

    def string(first, end):
        chars = "".join(chr(w >> 8) + chr(w & 0xFF) for w in words[first:end])
        return chars.strip() if chars.isprintable() else ""

    model, firmware = string(27, 47), string(23, 27)
    return (model, firmware) if model else None


def read_chunk(blksize):
    """How much to read at once: 1 MiB, or the file's block size where that is larger.

    ZFS reads a whole record for every O_DIRECT read that touches it, so a
    file with 16 MiB records read in pieces of 1 MiB would be read sixteen
    times over. ZFS reports the record size of a file as its st_blksize.
    """
    if CHUNK < blksize <= 64 * MiB and blksize % 4096 == 0:
        return blksize
    return CHUNK


def fiemap_encoded(fd, start, length):
    """Whether FIEMAP marks any extent in this range as encoded, which btrfs does for compressed data."""
    count = length // (128 * 1024) + 16
    buf = bytearray(32 + 56 * count)
    struct.pack_into("=QQIIII", buf, 0, start, length, 0, 0, count, 0)
    try:
        fcntl.ioctl(fd, FS_IOC_FIEMAP, buf)
    except OSError:
        return False
    mapped = min(struct.unpack_from("=I", buf, 20)[0], count)
    return any(struct.unpack_from("=I", buf, 32 + 56 * i + 40)[0] & FIEMAP_EXTENT_ENCODED for i in range(mapped))


def mask_host(text, host):
    """text with the host name, and the first label of it, replaced wherever it stands as a word."""
    for name in {host, host.split(".")[0]}:
        if len(name) >= 2:
            text = re.sub(r"(?<![A-Za-z0-9])" + re.escape(name) + r"(?![A-Za-z0-9])", "[host]", text, flags=re.I)
    return text


class _Statx:
    """statx(2) through ctypes, for the birth time that os.stat() does not give."""

    AT_FDCWD = -100
    FLAGS = 0x100 | 0x800       # AT_SYMLINK_NOFOLLOW | AT_NO_AUTOMOUNT
    MTIME, BTIME = 0x40, 0x800  # STATX_MTIME, STATX_BTIME

    def __init__(self):
        self.fn = None
        for name in (None, "libc.so.6"):
            try:
                fn = ctypes.CDLL(name, use_errno=True).statx
            except (OSError, AttributeError, TypeError):
                continue
            fn.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_uint, ctypes.c_void_p)
            fn.restype = ctypes.c_int
            self.fn = fn
            break
        self.buf = ctypes.create_string_buffer(256)

    def __call__(self, path):
        """(birth time or None, mtime) of path, or None where statx is unavailable."""
        if self.fn is None:
            return None
        if self.fn(self.AT_FDCWD, os.fsencode(path), self.FLAGS, self.MTIME | self.BTIME, self.buf) != 0:
            return None
        mask = struct.unpack_from("=I", self.buf, 0)[0]

        def stamp(offset):
            sec, nsec = struct.unpack_from("=qI", self.buf, offset)
            return sec + nsec / 1e9

        btime = stamp(80) if mask & self.BTIME else None
        return (btime if btime and btime > 0 else None), (stamp(112) if mask & self.MTIME else None)


class Machine:
    """Everything stalescan learns from the running system, in one place that tests can replace."""

    def __init__(self, sysroot="/sys", udev_dir="/run/udev/data", mountinfo="/proc/self/mountinfo"):
        self.sysroot = sysroot
        self.udev_dir = udev_dir
        self.mountinfo_path = mountinfo
        self._statx = None

    def now(self):
        return time.time()

    def euid(self):
        return os.geteuid()

    def hostname(self):
        return socket.gethostname()

    def kernel(self):
        return platform.release()

    def mountinfo(self):
        with open(self.mountinfo_path, encoding="utf-8", errors="surrogateescape") as f:
            return f.read()

    def statx(self, path):
        if self._statx is None:
            self._statx = _Statx()
        return self._statx(path)

    @staticmethod
    def read(path):
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                return f.read().strip()
        except OSError:
            return None

    def run(self, argv):
        """Standard output of a command that succeeded, else None."""
        exe = shutil.which(argv[0])
        for d in ("/usr/sbin", "/sbin", "/usr/local/sbin"):
            if exe is None and os.access(os.path.join(d, argv[0]), os.X_OK):
                exe = os.path.join(d, argv[0])
        if exe is None:
            return None
        try:
            done = subprocess.run([exe] + list(argv[1:]), capture_output=True, text=True, timeout=30,
                                  env=dict(os.environ, LC_ALL="C"))
        except (OSError, subprocess.SubprocessError):
            return None
        return done.stdout if done.returncode == 0 else None

    def sectors(self, names):
        """Sectors (512 bytes) read so far from these block devices, or None."""
        if not names:
            return None
        total = 0
        for name in names:
            text = self.read(os.path.join(self.sysroot, "class", "block", name, "stat"))
            try:
                total += int(text.split()[2])
            except (AttributeError, IndexError, ValueError):
                return None
        return total

    def temperature(self, disk):
        for path in disk.temp_inputs:
            try:
                return round(int(self.read(path)) / 1000)
            except (TypeError, ValueError):
                continue
        return None

    def fill_percent(self, path):
        try:
            s = os.statvfs(path)
        except OSError:
            return None
        used = s.f_blocks - s.f_bfree
        total = used + s.f_bavail
        return round(100 * used / total) if total > 0 else None

    def prober(self, counters, nbytes, noatime):
        return Prober(self, counters, nbytes, noatime)

    def compressed(self, fd, st, start, length):
        """Whether the filesystem stores the file compressed, so that the drive delivers much less than is read.

        ZFS counts the compressed size in st_blocks; a file stored in less than
        half its size is left out, since a read of it from the drive could look
        like one from a cache. Above that, the drive still delivers at least
        half the bytes, and the speed is at most twice the drive's. btrfs does
        not count compression in st_blocks, but FIEMAP marks its compressed
        extents as encoded, and it reads them past O_DIRECT through the page
        cache, so any compressed extent counts.
        """
        return 2 * 512 * st.st_blocks < st.st_size or fiemap_encoded(fd, start, length)

    def layout(self, mount):
        """The block devices beneath a mount, down to the drives."""
        lay = Layout(mount.fstype)
        if mount.fstype == "zfs":
            tops = self._zfs(mount, lay)
        elif mount.fstype == "btrfs":
            first = self._name_from_node(mount.source)
            tops = (self._btrfs_members(first) or [first]) if first else []
        elif mount.fstype == "bcachefs":
            tops = [n for n in (self._name_from_node(s) for s in mount.source.split(":")) if n]
        else:
            name = self._name_from_numbers(mount.major, mount.minor) if mount.major else None
            tops = [name or self._name_from_node(mount.source)]
        tops = [t for t in tops if t]
        lay.counters = [c for top in tops for c in self._accounting(top)]
        seen = set()
        for top in tops:
            self._descend(top, lay, seen)
        if not lay.disks:
            lay.notes.append("Could not tell which drive holds this filesystem.")
        elif len(lay.disks) > 1:
            lay.notes.append(f"The filesystem spans {len(lay.disks)} drives. Reads may come from any of them,"
                             " so the result belongs to all of them together.")
        return lay

    def _accounting(self, name):
        """The devices whose read counters count the reads of name.

        With NVMe native multipath the namespace head hands every request to
        hidden path devices, which count it on their whole disk; the counters
        of a partition of the head never move. Then the path devices count.
        """
        here = os.path.realpath(self._class_block(name))
        disk = os.path.basename(os.path.dirname(here)) if os.path.exists(os.path.join(here, "partition")) else name
        try:
            paths = sorted(os.listdir(os.path.join(self._class_block(disk), "multipath")))
        except OSError:
            paths = []
        return paths or [name]

    def _class_block(self, name):
        return os.path.join(self.sysroot, "class", "block", name)

    def _is_block(self, name):
        return bool(name) and os.path.isdir(self._class_block(name))

    def _name_from_numbers(self, major, minor):
        path = os.path.join(self.sysroot, "dev", "block", f"{major}:{minor}")
        name = os.path.basename(os.path.realpath(path)) if os.path.exists(path) else None
        return name if self._is_block(name) else None

    def _name_from_node(self, node):
        if not node.startswith("/"):
            return None
        name = os.path.basename(os.path.realpath(node))
        return name if self._is_block(name) else None

    def _zfs(self, mount, lay):
        lay.version = (self.read(os.path.join(self.sysroot, "module", "zfs", "version")) or "").split("-")[0]
        lay.private.append(mount.source)
        pool = mount.source.split("/")[0]
        tops = []
        out = self.run(["zpool", "list", "-vHPp", pool])
        if out:
            data, cache, lay.fill = parse_zpool_list(out)
            tops = [n for n in (self._name_from_node(p) for p in data) if n]
            if cache:
                lay.notes.append("The pool has a cache device (L2ARC). Reads it serves do not reach the drives"
                                 " below and are left out as cached.")
        if not tops:
            tops = self._zfs_members_from_udev(pool)
        version = parse_version(lay.version)
        if version and version < (2, 3):
            lay.notes.append(f"ZFS {lay.version} ignores O_DIRECT, so files in the ARC are read from memory.")
        elif version:
            direct = self.run(["zfs", "get", "-H", "-o", "value", "direct", mount.source])
            if direct and direct.strip() == "disabled":
                lay.notes.append("This dataset has direct=disabled, so ZFS ignores O_DIRECT and files in the"
                                 " ARC are read from memory.")
        return tops

    def _zfs_members_from_udev(self, pool):
        base = os.path.join(self.sysroot, "class", "block")
        try:
            names = sorted(os.listdir(base))
        except OSError:
            return []
        found = []
        for name in names:
            numbers = self.read(os.path.join(base, name, "dev"))
            props = self._udev(numbers) if numbers else {}
            if props.get("ID_FS_TYPE") == "zfs_member" and props.get("ID_FS_LABEL") == pool:
                found.append(name)
        return found

    def _udev(self, numbers):
        props = {}
        for line in (self.read(os.path.join(self.udev_dir, "b" + numbers)) or "").splitlines():
            if line.startswith("E:") and "=" in line:
                key, value = line[2:].split("=", 1)
                props[key] = value
        return props

    def _btrfs_members(self, first):
        base = os.path.join(self.sysroot, "fs", "btrfs")
        try:
            fsids = sorted(os.listdir(base))
        except OSError:
            return []
        for fsid in fsids:
            try:
                devices = sorted(os.listdir(os.path.join(base, fsid, "devices")))
            except OSError:
                continue
            if first in devices:
                return devices
        return []

    def _descend(self, name, lay, seen):
        if name in seen:
            return
        seen.add(name)
        here = os.path.realpath(self._class_block(name))
        if os.path.exists(os.path.join(here, "partition")):
            self._add_layer(lay, "partition")
            self._descend(os.path.basename(os.path.dirname(here)), lay, seen)
            return
        try:
            slaves = sorted(os.listdir(os.path.join(here, "slaves")))
        except OSError:
            slaves = []
        if slaves:
            kind = self._virtual_kind(name, here)
            self._add_layer(lay, kind)
            if kind == "bcache":
                lay.notes.append("The filesystem lies on bcache, so reads may come from its cache device.")
            dm_name = self.read(os.path.join(here, "dm", "name"))
            if dm_name:
                lay.private.append(dm_name)
            for slave in slaves:
                self._descend(slave, lay, seen)
            return
        if name.startswith("loop"):
            self._add_layer(lay, "loop device")
            lay.notes.append("The filesystem lies on a loop device, a file on another filesystem;"
                             " the drive beneath is not shown.")
            return
        lay.disks.append(self._disk(name, here))

    @staticmethod
    def _add_layer(lay, kind):
        if kind not in lay.layers:
            lay.layers.append(kind)

    def _virtual_kind(self, name, here):
        uuid = self.read(os.path.join(here, "dm", "uuid")) or ""
        for prefix, kind in (("CRYPT-VERITY-", "dm-verity"), ("CRYPT-INTEGRITY-", "dm-integrity"),
                             ("CRYPT-", "dm-crypt"), ("LVM-", "LVM"), ("mpath-", "multipath"), ("part", "partition")):
            if uuid.startswith(prefix):
                return kind
        level = self.read(os.path.join(here, "md", "level"))
        if level:
            return f"md {level}"
        if name.startswith("bcache"):
            return "bcache"
        return "device-mapper" if name.startswith("dm-") else "virtual device"

    def _disk(self, name, here):
        disk = Disk(name)
        size = self.read(os.path.join(here, "size")) or ""
        disk.size = int(size) * 512 if size.isdigit() else 0
        disk.rotational = self.read(os.path.join(here, "queue", "rotational")) == "1"
        link = os.path.join(here, "device")
        device = os.path.realpath(link) if os.path.exists(link) else here
        parts = here.split(os.sep)
        if name.startswith("nvme"):
            disk.transport = "NVMe"
            disk.model = self.read(os.path.join(device, "model")) or ""
            disk.firmware = self.read(os.path.join(device, "firmware_rev")) or ""
            disk.temp_inputs = (sorted(glob.glob(os.path.join(device, "hwmon*", "temp1_input")))
                                + sorted(glob.glob(os.path.join(device, "nvme*", "hwmon*", "temp1_input"))))
        elif name.startswith("sd"):
            vendor = self.read(os.path.join(device, "vendor")) or ""
            model = self.read(os.path.join(device, "model")) or ""
            disk.firmware = self.read(os.path.join(device, "rev")) or ""
            if any(re.fullmatch(r"usb\d+", p) for p in parts):
                disk.transport = "USB"
            elif any(re.fullmatch(r"ata\d+", p) for p in parts):
                disk.transport = "SATA"
            else:
                disk.transport = "SCSI"
            disk.model = model if disk.transport == "SATA" or vendor in ("", "ATA") else f"{vendor} {model}"
            if disk.transport == "SATA":
                identity = self._ata_identity(here, model)
                if identity:
                    disk.model, disk.firmware = identity
            disk.temp_inputs = sorted(glob.glob(os.path.join(device, "hwmon", "hwmon*", "temp1_input")))
        elif name.startswith("mmcblk"):
            disk.transport = "MMC/SD"
            disk.model = self.read(os.path.join(device, "name")) or ""
            disk.firmware = self.read(os.path.join(device, "fwrev")) or ""
        elif name.startswith(("vd", "xvd")):
            disk.transport, disk.model = "virtual", "virtual disk"
        elif name.startswith(("zram", "ram")):
            disk.transport, disk.model = "RAM", "RAM disk"
        return disk

    def _ata_identity(self, here, scsi_model):
        """Full model and firmware of a SATA drive; SCSI's view cuts them to 16 and 4 characters."""
        port = re.match(r"^(.*?/ata\d+)/", here)
        if not port:
            return None
        found = []
        for path in sorted(glob.glob(os.path.join(self.sysroot, "class", "ata_device", "*", "id"))):
            if os.path.realpath(path).startswith(port.group(1) + "/"):
                parsed = parse_ata_identify(self.read(path) or "")
                if parsed:
                    found.append(parsed)
        for parsed in found:
            if len(found) == 1 or parsed[0].startswith(scsi_model.strip()):
                return parsed
        return None


@dataclass
class Candidate:
    path: str
    size: int
    ino: int
    mtime_ns: int
    age: float
    group: int


@dataclass
class Scan:
    reservoirs: list
    seen: list
    files: int = 0
    links: int = 0
    considered: int = 0
    rewritten: int = 0
    unsettled: int = 0
    future: int = 0
    no_btime: int = 0
    not_owned: int = 0
    dirs_not_owned: int = 0
    dir_errors: int = 0


def scan(machine, root, root_dev, fstype, skip_dirs, min_size, noatime, rng, capacity, progress=None):
    """Walk one filesystem below root and keep a random sample of each age group.

    Like `find -xdev`, the walk stays on root's device and does not enter
    other mount points. A file with several hard links counts once. Each age
    group keeps a reservoir of at most capacity candidates, a uniform random
    choice from all of its files.
    """
    linked = set()
    noatime_files, noatime_dirs = noatime
    euid = machine.euid()
    now = machine.now()
    sc = Scan([[] for _ in GROUPS], [0] * len(GROUPS))
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC | os.O_NOFOLLOW
    if noatime_dirs:
        flags |= os.O_NOATIME
    stack = [root]
    while stack:
        directory = stack.pop()
        try:
            fd = os.open(directory, flags)
        except OSError:
            sc.dir_errors += 1
            continue
        try:
            with os.scandir(fd) as entries:
                for entry in entries:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            st = entry.stat(follow_symlinks=False)
                            path = os.path.join(directory, entry.name)
                            if st.st_dev != root_dev or path in skip_dirs or (fstype == "zfs" and entry.name == ".zfs"):
                                continue
                            if noatime_dirs and euid != 0 and st.st_uid != euid:
                                sc.dirs_not_owned += 1
                                continue
                            stack.append(path)
                        elif entry.is_file(follow_symlinks=False):
                            sc.files += 1
                            if progress and sc.files % 512 == 0:
                                progress.update(f"looking at files: {sc.files}")
                            st = entry.stat(follow_symlinks=False)
                            if st.st_size < min_size or st.st_dev != root_dev:
                                continue
                            if st.st_nlink > 1:
                                if st.st_ino in linked:
                                    sc.links += 1
                                    continue
                                linked.add(st.st_ino)
                            _consider(machine, sc, os.path.join(directory, entry.name), st, now,
                                      noatime_files and euid != 0 and st.st_uid != euid, rng, capacity)
                    except OSError:
                        continue
        except OSError:
            sc.dir_errors += 1
        finally:
            os.close(fd)
    return sc


def _consider(machine, sc, path, st, now, not_owned, rng, capacity):
    if not_owned:
        sc.not_owned += 1
        return
    sc.considered += 1
    times = machine.statx(path)
    btime, mtime = times if times else (None, None)
    if mtime is None:
        mtime = st.st_mtime
    if btime is None:
        sc.no_btime += 1
    latest = mtime if btime is None else max(btime, mtime)
    if latest > now + 60:
        sc.future += 1
        return
    if now - latest < SETTLE_SECONDS:
        sc.unsettled += 1
        return
    if btime is not None and mtime > btime + WRITE_ONCE_SLACK:
        sc.rewritten += 1
        return
    age = (now - latest) / DAY
    group = group_of(age)
    sc.seen[group] += 1
    candidate = Candidate(path, st.st_size, st.st_ino, st.st_mtime_ns, age, group)
    pool = sc.reservoirs[group]
    if len(pool) < capacity:
        pool.append(candidate)
    else:
        slot = rng.randrange(sc.seen[group])
        if slot < capacity:
            pool[slot] = candidate


def allocate(counts, total):
    """Split total over the groups as evenly as their sizes allow.

    A group with fewer files than its share gives the rest to the others; a
    remainder that does not divide goes to the youngest groups first.
    """
    quota = [0] * len(counts)
    left = total
    open_groups = [i for i, c in enumerate(counts) if c > 0]
    while left > 0 and open_groups:
        share, extra = divmod(left, len(open_groups))
        still_open = []
        for k, i in enumerate(open_groups):
            take = min(share + (1 if k < extra else 0), counts[i] - quota[i])
            quota[i] += take
            left -= take
            if quota[i] < counts[i]:
                still_open.append(i)
        open_groups = still_open
    return quota


@dataclass
class Reading:
    candidate: Candidate
    nbytes: int
    seconds: float
    drive_bytes: int | None
    second: float | None = None
    slow: bool = False
    unconfirmed: bool = False

    @property
    def mbps(self):
        return self.nbytes / self.seconds / 1e6

    @property
    def cached(self):
        return self.drive_bytes is not None and self.drive_bytes * CACHED_FRACTION < self.nbytes


class Prober:
    """Reads the start of a file with O_DIRECT and times it."""

    def __init__(self, machine, counters, nbytes, noatime):
        self.machine = machine
        self.counters = counters
        self.nbytes = nbytes
        self.flags = os.O_RDONLY | os.O_DIRECT | os.O_CLOEXEC | os.O_NOFOLLOW | (os.O_NOATIME if noatime else 0)
        self.buffers = {}
        self.counters_work = machine.sectors(counters) is not None

    def read(self, candidate, nbytes=None, offset=0, far=False):
        """A Reading, or why the file was not read.

        far reads the last piece of the file instead, as far from its start as
        the file allows. The reasons for not reading a file are no-direct,
        unreadable, changed, small, sparse and compressed.
        """
        nbytes = nbytes or self.nbytes
        try:
            fd = os.open(candidate.path, self.flags)
        except OSError as e:
            return "no-direct" if e.errno == errno.EINVAL else "unreadable"
        try:
            st = os.fstat(fd)
            if st.st_ino != candidate.ino or st.st_mtime_ns != candidate.mtime_ns:
                return "changed"
            chunk = read_chunk(st.st_blksize)
            nbytes = -(-max(nbytes, chunk) // chunk) * chunk
            if far:
                offset = (st.st_size - nbytes) // chunk * chunk
                if offset < nbytes:
                    return "small"
            if st.st_size < offset + nbytes:
                return "small"
            try:
                if os.lseek(fd, offset, os.SEEK_HOLE) < offset + nbytes:
                    return "sparse"
            except OSError:
                pass
            if self.machine.compressed(fd, st, offset, nbytes):
                return "compressed"
            if chunk not in self.buffers:
                self.buffers[chunk] = mmap.mmap(-1, chunk)
            buf = self.buffers[chunk]
            before = self.machine.sectors(self.counters) if self.counters_work else None
            got = 0
            start = time.perf_counter_ns()
            for pos in range(offset, offset + nbytes, chunk):
                n = os.preadv(fd, [buf], pos)
                got += n
                if n < chunk:
                    break
            seconds = (time.perf_counter_ns() - start) / 1e9
            after = self.machine.sectors(self.counters) if self.counters_work else None
        except OSError as e:
            return "no-direct" if e.errno == errno.EINVAL else "unreadable"
        finally:
            os.close(fd)
        if got < nbytes:
            return "changed"
        drive = None if before is None or after is None else (after - before) * 512
        return Reading(candidate, got, max(seconds, 1e-9), drive)


def delivered(result):
    """Whether a read result is a Reading that the drive delivered."""
    return isinstance(result, Reading) and not result.cached


def plan(reservoirs, quota, rng):
    """Per group a shuffled queue of candidates, and the order of the groups to read.

    The groups are read interleaved at random, so that another program using
    the drive slows all of them alike rather than one.
    """
    queues = []
    for pool in reservoirs:
        queue = list(pool)
        rng.shuffle(queue)
        queues.append(queue)
    slots = [g for g, n in enumerate(quota) for _ in range(n)]
    rng.shuffle(slots)
    return queues, slots


def warm_up(prober, queues, quota):
    """Wake the drive before the first timed read.

    An idle NVMe drive sits in a power-saving state and a hard disk may have
    spun down; the first read pays for waking it. The warm-up reads a file the
    sample does not need, or else a piece past the measured start of a file.
    """
    spare = [q[0] for g, q in enumerate(queues) if len(q) > quota[g]]
    for candidate in spare[:3]:
        queues[candidate.group].remove(candidate)
        if delivered(prober.read(candidate, CHUNK)):
            return
    tries = 0
    for queue in queues:
        for candidate in queue:
            if candidate.size >= prober.nbytes + CHUNK and tries < 3:
                tries += 1
                if delivered(prober.read(candidate, CHUNK, prober.nbytes)):
                    return


@dataclass
class Measurement:
    readings: list = field(default_factory=list)
    cached: int = 0
    skipped: dict = field(default_factory=dict)
    threshold: float | None = None
    reference: list = field(default_factory=list)
    fast_again: int = 0
    unconfirmed: int = 0
    reads: int = 0
    unmoved: int = 0


def measure(prober, queues, slots, progress=None):
    """Fill every slot with a file of its group that the drive delivered."""
    m = Measurement()
    for k, group in enumerate(slots):
        if progress:
            progress.update(f"reading files: {k + 1} of {len(slots)}")
        queue = queues[group]
        while queue:
            result = prober.read(queue.pop())
            if isinstance(result, str):
                m.skipped[result] = m.skipped.get(result, 0) + 1
                continue
            m.reads += 1
            m.unmoved += result.drive_bytes == 0
            if result.cached:
                m.cached += 1
            else:
                m.readings.append(result)
                break
    return m


def reference_groups(counts):
    """The youngest group, or the two youngest together, if they hold enough files."""
    if counts[0] >= MIN_REFERENCE:
        return [0]
    if counts[0] + counts[1] >= MIN_REFERENCE:
        return [0, 1]
    return []


def confirm(m, prober, rng, progress=None):
    """Set the slow threshold from the reference and confirm each slow file by a second read.

    A file counts as slow below a fifth of the reference group's median. It
    stays slow only if a second read is slow too: aged data stays slow when it
    is read again, while a delay caused by another program does not recur.
    Where the first read filled a cache (ZFS before 2.3, a fallback to
    buffered reads), the second read of the same piece comes from there and
    says nothing; then the last piece of the file is read, which is as old,
    since only files written in one go are kept. A file that no second read
    from the drive can confirm is unconfirmed: neither slow nor fast.
    """
    counts = [0] * len(GROUPS)
    for r in m.readings:
        counts[r.candidate.group] += 1
    m.reference = reference_groups(counts)
    if not m.reference:
        return
    m.threshold = statistics.median(
        r.mbps for r in m.readings if r.candidate.group in m.reference) / SLOW_FACTOR
    suspects = [r for r in m.readings if r.mbps < m.threshold]
    rng.shuffle(suspects)
    for k, r in enumerate(suspects):
        if progress:
            progress.update(f"reading slow files again: {k + 1} of {len(suspects)}")
        again = prober.read(r.candidate)
        if not delivered(again):
            again = prober.read(r.candidate, far=True)
        if delivered(again):
            r.second = again.mbps
            r.slow = r.second < m.threshold
            m.fast_again += not r.slow
        else:
            r.unconfirmed = True
            m.unconfirmed += 1


@dataclass
class GroupStat:
    files: int = 0
    slow: int = 0
    median: float | None = None
    unconfirmed: int = 0


@dataclass
class Verdict:
    code: int
    word: str
    detail: str


def group_stats(readings):
    stats = [GroupStat() for _ in GROUPS]
    speeds = [[] for _ in GROUPS]
    for r in readings:
        g = r.candidate.group
        stats[g].files += 1
        stats[g].slow += r.slow
        stats[g].unconfirmed += r.unconfirmed
        speeds[g].append(r.mbps)
    for s, values in zip(stats, speeds):
        s.median = statistics.median(values) if values else None
    return stats


def judge(stats, reference, old_files):
    """The verdict from the files and slow files per age group.

    reference holds the indices of the reference groups, old_files the number
    of files read whose data is older than three months. Unconfirmed files
    count as slow in the reference, which can only make a verdict harder, and
    an old group cannot be found affected by them, only left undecided.
    """
    if not reference:
        young = stats[0].files + stats[1].files
        return Verdict(NO_VERDICT, "none",
                       f"only {count(young, 'file')} younger than 4 weeks {were(young)} read from the drive,"
                       f" and at least {MIN_REFERENCE} are needed to compare with")
    ref_n = sum(stats[g].files for g in reference)
    ref_s = sum(stats[g].slow + stats[g].unconfirmed for g in reference)
    if 100 * ref_s > BUSY_PERCENT * ref_n:
        return Verdict(NO_VERDICT, "none",
                       f"{ref_s} of {ref_n} fresh files read slowly as well, so the drive was probably busy;"
                       " run it again when nothing else uses the drive")

    def stands_out(slow, files, percent):
        return 100 * slow >= percent * files and slow * ref_n >= CONTRAST * ref_s * files

    old = [g for g in range(max(reference) + 1, len(GROUPS)) if stats[g].files]
    old_n = sum(stats[g].files for g in old)
    old_s = sum(stats[g].slow for g in old)
    old_u = sum(stats[g].unconfirmed for g in old)

    def affected(with_unconfirmed):
        def slow(g):
            return stats[g].slow + (stats[g].unconfirmed if with_unconfirmed else 0)
        total = sum(slow(g) for g in old)
        hot = [g for g in old if slow(g) >= GROUP_SLOW and stands_out(slow(g), stats[g].files, GROUP_PERCENT)]
        return bool(hot) or (total >= POOLED_SLOW and stands_out(total, old_n, POOLED_PERCENT))

    weeks = GROUPS[max(reference)][2] // 7
    counts = f"{old_s} of {old_n} files older than {weeks} weeks are slow, and {ref_s} of {ref_n} fresh files"
    if affected(False):
        return Verdict(AFFECTED, "affected", counts)
    if affected(True):
        return Verdict(NO_VERDICT, "none",
                       f"{old_s} of {old_n} files older than {weeks} weeks are slow, and {old_u} more read slowly"
                       " once but could not be read a second time from the drive; with them the drive would"
                       " count as affected")
    if old_files < MIN_OLD:
        return Verdict(NO_VERDICT, "none",
                       f"no sign of the fault so far, but only {old_files} of the files read are older than"
                       f" 3 months, and at least {MIN_OLD} are needed")
    for g in old:
        slow = stats[g].slow + stats[g].unconfirmed
        if 100 * slow >= GROUP_PERCENT * stats[g].files:
            return Verdict(NO_VERDICT, "none",
                           f"{slow} of {stats[g].files} files aged {GROUPS[g][0]} read slowly,"
                           " too few to tell; run it again with more files, for example --files 720")
    return Verdict(HEALTHY, "healthy", counts)


def count(n, noun):
    """"1 file", "2 files"."""
    return f"{n} {noun}" if n == 1 else f"{n} {noun}s"


def were(n):
    return "was" if n == 1 else "were"


def size_text(nbytes):
    if nbytes >= 1e12:
        return f"{nbytes / 1e12:.1f} TB"
    if nbytes >= 1e9:
        return f"{nbytes / 1e9:.0f} GB"
    return f"{nbytes / 1e6:.0f} MB"


def disk_text(disk):
    kind = "hard disk" if disk.rotational else disk.transport
    parts = [disk.model or f"unknown drive ({disk.name})"]
    if disk.firmware:
        parts.append(f"firmware {disk.firmware}")
    if disk.size:
        parts.append(size_text(disk.size))
    parts.append(kind)
    return ", ".join(parts)


def filesystem_text(lay):
    text = lay.fstype + (f" {lay.version}" if lay.version else "")
    for layer in lay.layers:
        text += " on a partition" if layer == "partition" else f" on {layer}"
    if lay.fill is not None:
        text += f", {lay.fill}% full"
    return text


def display(path):
    return os.fsencode(path).decode("utf-8", "backslashreplace")


@dataclass
class Result:
    lay: Layout
    sc: Scan | None
    m: Measurement | None
    stats: list
    verdict: Verdict
    notes: list
    files: int
    mib: int


def headline(verdict):
    if verdict.code == AFFECTED:
        return "Verdict: affected. Old data reads much more slowly than fresh data."
    if verdict.code == HEALTHY:
        return "Verdict: no sign of the fault. Old data reads as fast as fresh data."
    return "Verdict: none."


def _field(label, text):
    return textwrap.wrap(text, WIDTH, initial_indent=f"{label:<13}", subsequent_indent=" " * 13)


def format_human(res):
    lines = [f"stalescan {__version__}", ""]
    disks = res.lay.disks
    for i, disk in enumerate(disks):
        lines += _field("Drive:" if len(disks) == 1 else f"Drive {i + 1}:", disk_text(disk))
    for i, disk in enumerate(disks):
        if disk.temp_start is not None or disk.temp_end is not None:
            start = "?" if disk.temp_start is None else disk.temp_start
            end = "?" if disk.temp_end is None else disk.temp_end
            lines += _field("Temperature:" if len(disks) == 1 else f"Temp. {i + 1}:",
                            f"{start} C at the start, {end} C at the end")
    lines += _field("Filesystem:", filesystem_text(res.lay))
    if res.sc is not None:
        sc = res.sc
        kind = "" if sc.no_btime else " written in one go"
        text = (f"{len(res.m.readings)} files, the first {res.mib} MiB of each, read with O_DIRECT, out of"
                f" {sum(sc.seen)} files of at least {res.mib} MiB{kind}")
        if sc.rewritten:
            text += f"; files changed after they were written do not count ({sc.rewritten} of them)"
        lines += _field("Sample:", text)
    if res.m is not None and res.m.readings:
        lines += ["", f"{'Age of data':<14}{'Files':>6}{'Median MB/s':>13}{'Slow':>7}"]
        for g, (label, _, _) in enumerate(GROUPS):
            s = res.stats[g]
            if not s.files:
                lines.append(f"{label:<14}{0:>6}{'-':>13}{'-':>7}")
                continue
            share = f"{100 * s.slow / s.files:.0f}%" if res.m.threshold else "-"
            mark = "   reference" if g in res.m.reference else ""
            if s.unconfirmed:
                mark += f"   {s.unconfirmed} unconfirmed"
            lines.append(f"{label:<14}{s.files:>6}{s.median:>13.0f}{share:>7}{mark}")
        if res.m.threshold:
            lines += [""] + textwrap.wrap(
                f"Slow means below {res.m.threshold:.0f} MB/s, a fifth of the median of the reference group,"
                " on a first and a second read.", WIDTH)
    lines += ["", headline(res.verdict)]
    lines += textwrap.wrap(res.verdict.detail[:1].upper() + res.verdict.detail[1:] + ".", WIDTH)
    if res.notes:
        lines += ["", "Notes:"]
        for note in res.notes:
            lines += textwrap.wrap(note, WIDTH, initial_indent="- ", subsequent_indent="  ")
    return "\n".join(lines) + "\n"


def format_paths(res, root):
    lines = [f"Checked: {display(root)}"]
    if res.lay.private:
        lines.append("Names: " + ", ".join(display(p) for p in res.lay.private))
    if res.m is not None:
        lines.append(f"{'Days':>8}{'MB/s':>8}  {'':<12}Path")
        for r in sorted(res.m.readings, key=lambda r: r.candidate.age):
            note = "slow" if r.slow else ("unconfirmed" if r.unconfirmed else
                                          ("fast again" if r.second is not None else ""))
            lines.append(f"{r.candidate.age:>8.1f}{r.mbps:>8.0f}  {note:<12}{display(r.candidate.path)}")
    return "\n".join(lines) + "\n\n"


def birth_times(sc):
    """Whether the files looked at had birth times: yes, no or partly."""
    if not sc.no_btime:
        return "yes"
    return "no" if sc.no_btime >= sc.considered else "partly"


def format_report(res, machine):
    """The block for submitting a measurement: key: value lines, no paths, serials or host name."""
    kernel = mask_host(machine.kernel(), machine.hostname() or "")
    rows = [("stalescan-report", REPORT_FORMAT), ("version", __version__),
            ("date", time.strftime("%Y-%m-%d", time.gmtime(machine.now()))), ("kernel", kernel),
            ("drives", len(res.lay.disks))]
    for i, disk in enumerate(res.lay.disks):
        suffix = "" if i == 0 else f"_{i + 1}"
        rows += [(f"model{suffix}", disk.model or "unknown"), (f"firmware{suffix}", disk.firmware or "unknown"),
                 (f"size_gb{suffix}", round(disk.size / 1e9)), (f"transport{suffix}", disk.transport),
                 (f"rotational{suffix}", "yes" if disk.rotational else "no"),
                 (f"temperature_start_c{suffix}", "" if disk.temp_start is None else disk.temp_start),
                 (f"temperature_end_c{suffix}", "" if disk.temp_end is None else disk.temp_end)]
    rows += [("filesystem", res.lay.fstype), ("filesystem_version", res.lay.version),
             ("layers", ", ".join(res.lay.layers)), ("fill_percent", "" if res.lay.fill is None else res.lay.fill)]
    if res.sc is not None and res.m is not None:
        rows += [("read_mib", res.mib), ("files_read", len(res.m.readings)),
                 ("birth_times", birth_times(res.sc)), ("cached_reads", res.m.cached),
                 ("fast_on_second_read", res.m.fast_again), ("unconfirmed", res.m.unconfirmed),
                 ("left_out", " ".join(f"{k}={v}" for k, v in sorted(res.m.skipped.items()))),
                 ("reference", "+".join(GROUPS[g][1] for g in res.m.reference)),
                 ("slow_below_mbps", "" if res.m.threshold is None else round(res.m.threshold))]
        for g, (_, key, _) in enumerate(GROUPS):
            s = res.stats[g]
            value = f"files={s.files}"
            if s.files:
                value += f" median_mbps={s.median:.0f} slow={s.slow} unconfirmed={s.unconfirmed}"
            rows.append((f"group_{key}", value))
    rows += [("verdict", res.verdict.word), ("verdict_detail", res.verdict.detail), ("exit_code", res.verdict.code)]
    rows += [("note", n) for n in res.notes]
    return "".join(f"{k}: {' '.join(str(v).split())}\n" for k, v in rows)


class Progress:
    """One line of progress on a terminal, overwritten in place."""

    def __init__(self, stream, enabled):
        self.stream, self.enabled, self.last, self.shown = stream, enabled, 0.0, False

    def update(self, text):
        now = time.monotonic()
        if self.enabled and now - self.last >= 0.2:
            self.last, self.shown = now, True
            self.stream.write("\r\033[K" + text)
            self.stream.flush()

    def done(self):
        if self.shown:
            self.stream.write("\r\033[K")
            self.stream.flush()


def run_notes(lay, sc, m, prober):
    notes = list(lay.notes)
    if any(d.rotational for d in lay.disks):
        notes.append("This is a hard disk. The fault concerns flash memory; on a hard disk, old files read"
                     " slowly when they are fragmented.")
    if any(d.transport == "USB" for d in lay.disks):
        notes.append("The drive is connected through USB; model and firmware may be those of the adapter.")
    if sc.no_btime:
        notes.append(f"Without a birth time, a file counts whether or not it was written in one go, and its age"
                     f" comes from the modification time alone, so that a copy that kept its timestamps looks older"
                     f" than its data. This applies to {count(sc.no_btime, 'file')}.")
    if sc.not_owned or sc.dirs_not_owned:
        notes.append(f"Left out because they are not yours: {count(sc.not_owned, 'file')} and"
                     f" {count(sc.dirs_not_owned, 'directory').replace('directorys', 'directories')}. This"
                     f" filesystem updates access times, so reading them would write to the drive.")
    if m.reads >= 5 and m.unmoved == m.reads:
        notes.append("The drive's read counters did not move during the whole run, so every read looked as if"
                     " it came from a cache. Either everything was cached, or these counters do not count reads"
                     " (as with partitions on some NVMe multipath setups).")
    elif m.cached:
        notes.append(f"{count(m.cached, 'read')} came from a cache, not from the drive, and {were(m.cached)}"
                     f" left out.")
    if not prober.counters_work:
        notes.append("The drive's read counters are not available, so reads served from a cache cannot be"
                     " recognised and count as well.")
    if m.skipped.get("compressed"):
        n = m.skipped["compressed"]
        notes.append(f"{count(n, 'file')} stored compressed {were(n)} left out: the drive delivers less than such"
                     f" a file holds, so its speed is not the drive's.")
    if m.unconfirmed:
        notes.append(f"{count(m.unconfirmed, 'file')} read slowly once but could not be read a second time from"
                     f" the drive, because a cache held the data; such files count neither as slow nor as fast.")
    if m.skipped.get("no-direct"):
        n = m.skipped["no-direct"]
        notes.append(f"{count(n, 'file')} could not be read with O_DIRECT and {were(n)} left out.")
    if m.fast_again:
        notes.append(f"{count(m.fast_again, 'file')} read slowly once but fast on a second read; such files do"
                     f" not count as slow (another program probably used the drive).")
    return notes


def check(args, machine, out, err):
    progress = Progress(err, not args.quiet and err.isatty())
    root = os.path.realpath(os.path.expanduser(args.path))
    try:
        st = os.stat(root)
    except OSError as e:
        err.write(f"stalescan: {args.path}: {e.strerror}\n")
        return ERROR
    if not stat.S_ISDIR(st.st_mode):
        err.write(f"stalescan: {args.path}: not a directory\n")
        return ERROR
    mounts = parse_mountinfo(machine.mountinfo())
    mount = find_mount(mounts, root, st.st_dev)
    if mount is None:
        lay = Layout("unknown", notes=["Could not find the filesystem in the mount table."])
    else:
        lay = machine.layout(mount)
    if lay.fill is None:
        lay.fill = machine.fill_percent(root)
    reason = unsuitable(lay.fstype)
    if reason is None and lay.disks and all(d.transport == "RAM" for d in lay.disks):
        reason = "held in memory, not on a drive"
    if reason is None and "loop device" in lay.layers:
        reason = ("on a loop device, an image file on another filesystem; check the filesystem that holds the"
                  " image instead")
    if reason is None and mount is not None and is_fuse(lay.fstype) and not {"noatime", "ro"} & mount.options:
        reason = ("run by a FUSE program that keeps access times itself and would write them on every read;"
                  " mount it with noatime or read-only to check it")
    if reason or mount is None:
        verdict = Verdict(NO_VERDICT, "none", f"this filesystem is {reason}" if reason else
                          "the filesystem of this path is unknown")
        return emit(args, machine, out, Result(lay, None, None, [], verdict, lay.notes, args.files, args.mib), root)

    noatime = atime_policy(mount.options)
    if noatime[1] and machine.euid() not in (0, st.st_uid):
        verdict = Verdict(NO_VERDICT, "none",
                          "this directory is not yours and the filesystem updates access times, so even listing"
                          " it would write to the drive; choose a directory of your own, or run as root")
        return emit(args, machine, out, Result(lay, None, None, [], verdict, lay.notes, args.files, args.mib), root)
    skip = {m.mountpoint for m in mounts if m.mountpoint != root and is_under(m.mountpoint, root)}
    rng = random.Random(args.seed)
    nbytes = args.mib * MiB
    sc = scan(machine, root, st.st_dev, lay.fstype, skip, nbytes, noatime, rng, 2 * args.files, progress)
    quota = allocate([len(pool) for pool in sc.reservoirs], args.files)
    queues, slots = plan(sc.reservoirs, quota, rng)
    prober = machine.prober(lay.counters, nbytes, noatime[0])
    if not prober.counters_work and (lay.fstype in CACHING_FS or is_fuse(lay.fstype)):
        verdict = Verdict(NO_VERDICT, "none",
                          "the drive's read counters are not available, and this filesystem may serve O_DIRECT"
                          " reads from a cache, so no read can be shown to come from the drive")
        return emit(args, machine, out, Result(lay, sc, Measurement(), group_stats([]), verdict, lay.notes,
                                               args.files, args.mib), root)
    for disk in lay.disks:
        disk.temp_start = machine.temperature(disk)
    warm_up(prober, queues, quota)
    m = measure(prober, queues, slots, progress)
    confirm(m, prober, rng, progress)
    for disk in lay.disks:
        disk.temp_end = machine.temperature(disk)
    progress.done()

    stats = group_stats(m.readings)
    old_files = sum(1 for r in m.readings if r.candidate.age >= OLD_DAYS)
    if not m.readings and m.skipped.get("no-direct"):
        verdict = Verdict(NO_VERDICT, "none", "this filesystem does not support O_DIRECT")
    elif not sum(sc.seen):
        verdict = Verdict(NO_VERDICT, "none", f"there are no files of at least {args.mib} MiB to read")
    else:
        verdict = judge(stats, m.reference, old_files)
    res = Result(lay, sc, m, stats, verdict, run_notes(lay, sc, m, prober), args.files, args.mib)
    return emit(args, machine, out, res, root)


def emit(args, machine, out, res, root):
    if args.paths:
        out.write(format_paths(res, root))
    out.write(format_report(res, machine) if args.report else format_human(res))
    return res.verdict.code


def build_parser():
    parser = argparse.ArgumentParser(
        prog="stalescan",
        description="Check whether a drive reads data that was written weeks or months ago much more slowly"
                    " than fresh data.",
        epilog="Exit status: 0 no sign of the fault, 1 old data reads much more slowly than fresh data,"
               " 2 error, 3 no verdict possible.")
    parser.add_argument("path", nargs="?", default="~", metavar="PATH",
                        help="a directory on the filesystem to check; only that filesystem is read"
                             " (default: your home directory)")
    parser.add_argument("-n", "--files", type=int, default=240, metavar="N",
                        help="number of files to read (default: 240)")
    parser.add_argument("--mib", type=int, default=4, metavar="M",
                        help="MiB to read from the start of each file; smaller files are not used (default: 4)")
    parser.add_argument("--paths", action="store_true", help="also list every file read, with its path")
    parser.add_argument("--report", action="store_true",
                        help="print key: value lines to submit the measurement, without paths, serial numbers"
                             " or host name")
    parser.add_argument("--seed", type=int, metavar="S", help="seed for the random choice of files")
    parser.add_argument("-q", "--quiet", action="store_true", help="no progress messages")
    parser.add_argument("--version", action="version", version=f"stalescan {__version__}")
    return parser


def main(argv=None, machine=None, out=None, err=None):
    out = out or sys.stdout
    err = err or sys.stderr
    parser = build_parser()
    args = parser.parse_args(argv)
    if not 10 <= args.files <= 100000:
        parser.error("--files must lie between 10 and 100000")
    if not 1 <= args.mib <= 1024:
        parser.error("--mib must lie between 1 and 1024")
    try:
        return check(args, machine or Machine(), out, err)
    except KeyboardInterrupt:
        err.write("\nstalescan: interrupted\n")
        return 130
    except BrokenPipeError:
        try:
            os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        except (OSError, ValueError, AttributeError):
            pass
        return ERROR
    except Exception:
        traceback.print_exc(file=err)
        err.write("stalescan: internal error; please report it with the lines above\n")
        return ERROR


if __name__ == "__main__":
    sys.exit(main())
