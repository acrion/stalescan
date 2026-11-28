import os
import unittest

import support  # noqa: F401
import stalescan


MOUNTINFO = """\
22 1 0:21 / / rw,relatime shared:1 - zfs rpool/ROOT/default rw,xattr,posixacl
35 22 0:33 / /home rw,nodev,noatime shared:17 - zfs rpool/HOME/default rw,xattr,posixacl
40 22 259:2 / /boot/efi rw,relatime shared:20 - vfat /dev/nvme0n1p1 rw,fmask=0022
41 35 0:45 / /home/alice/my\\040disk rw,relatime shared:30 - btrfs /dev/mapper/data rw,space_cache=v2,subvolid=5
42 22 0:46 / /tmp rw,nosuid,nodev shared:31 - tmpfs tmpfs rw,size=8G
"""


class MountinfoTest(unittest.TestCase):
    def test_fields_and_escapes(self):
        """The kernel escapes a space in a mount point as \\040; the parser has to undo it."""
        mounts = stalescan.parse_mountinfo(MOUNTINFO)
        self.assertEqual(len(mounts), 5)
        btrfs = mounts[3]
        self.assertEqual(btrfs.mountpoint, "/home/alice/my disk")
        self.assertEqual((btrfs.major, btrfs.minor), (0, 45))
        self.assertEqual(btrfs.fstype, "btrfs")
        self.assertEqual(btrfs.source, "/dev/mapper/data")
        self.assertIn("relatime", btrfs.options)

    def test_optional_fields_of_any_number(self):
        """Between the options and the separator stand zero or more optional fields."""
        text = ("50 22 8:1 / /mnt/a rw - ext4 /dev/sda1 rw\n"
                "51 22 8:2 / /mnt/b rw shared:3 master:2 propagate_from:1 - xfs /dev/sda2 rw\n")
        mounts = stalescan.parse_mountinfo(text)
        self.assertEqual([m.fstype for m in mounts], ["ext4", "xfs"])
        self.assertEqual([m.source for m in mounts], ["/dev/sda1", "/dev/sda2"])

    def test_broken_lines_are_skipped(self):
        mounts = stalescan.parse_mountinfo("garbage\n\n" + MOUNTINFO.splitlines()[0])
        self.assertEqual(len(mounts), 1)

    def test_the_real_mount_table_holds_the_current_directory(self):
        if not os.path.exists("/proc/self/mountinfo"):
            self.skipTest("no /proc")
        machine = stalescan.Machine()
        here = os.path.realpath(".")
        mount = stalescan.find_mount(stalescan.parse_mountinfo(machine.mountinfo()), here, os.stat(here).st_dev)
        self.assertIsNotNone(mount)


class FindMountTest(unittest.TestCase):
    mounts = stalescan.parse_mountinfo(MOUNTINFO)

    def test_deepest_mount_with_the_same_device(self):
        mount = stalescan.find_mount(self.mounts, "/home/alice", os.makedev(0, 33))
        self.assertEqual(mount.mountpoint, "/home")

    def test_mount_point_below_does_not_capture_a_sibling(self):
        """/home/alice/my disk must not claim /home/alice/my diskette."""
        mount = stalescan.find_mount(self.mounts, "/home/alice/my diskette", os.makedev(0, 33))
        self.assertEqual(mount.mountpoint, "/home")

    def test_subvolume_with_its_own_device_number(self):
        """A btrfs subvolume that is not mounted by itself reports a device number that no mount has.

        Such a path still belongs to the btrfs mount above it, the deepest
        mount point that contains it.
        """
        mount = stalescan.find_mount(self.mounts, "/home/alice/my disk/sub", os.makedev(0, 77))
        self.assertEqual(mount.fstype, "btrfs")

    def test_over_mounted_point(self):
        """A second filesystem mounted on /home hides the first; files below report its device."""
        text = MOUNTINFO + "60 35 8:17 / /home rw - ext4 /dev/sdb1 rw\n"
        mount = stalescan.find_mount(stalescan.parse_mountinfo(text), "/home/x", os.makedev(8, 17))
        self.assertEqual(mount.source, "/dev/sdb1")

    def test_root_path(self):
        mount = stalescan.find_mount(self.mounts, "/", os.makedev(0, 21))
        self.assertEqual(mount.source, "rpool/ROOT/default")


class PolicyTest(unittest.TestCase):
    def test_noatime_and_read_only_mounts_need_no_care(self):
        self.assertEqual(stalescan.atime_policy(frozenset({"rw", "noatime"})), (False, False))
        self.assertEqual(stalescan.atime_policy(frozenset({"ro", "relatime"})), (False, False))

    def test_relatime_needs_o_noatime_for_files_and_directories(self):
        self.assertEqual(stalescan.atime_policy(frozenset({"rw", "relatime"})), (True, True))

    def test_nodiratime_spares_only_directories(self):
        self.assertEqual(stalescan.atime_policy(frozenset({"rw", "relatime", "nodiratime"})), (True, False))

    def test_unsuitable_filesystems(self):
        for fstype in ("nfs4", "cifs", "fuse.sshfs", "virtiofs"):
            self.assertIn("network", stalescan.unsuitable(fstype), fstype)
        for fstype in ("tmpfs", "ramfs"):
            self.assertIn("memory", stalescan.unsuitable(fstype), fstype)
        self.assertIn("overlay", stalescan.unsuitable("overlay"))
        for fstype in ("ext4", "xfs", "btrfs", "zfs", "f2fs", "bcachefs", "fuse.ntfs-3g"):
            self.assertIsNone(stalescan.unsuitable(fstype), fstype)


if __name__ == "__main__":
    unittest.main()
