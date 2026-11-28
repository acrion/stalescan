"""From a mount to the drives beneath it, on /sys trees laid out as the kernel lays them out."""

import os
import unittest

import support
import stalescan
from stalescan import Mount

SERIAL = "SERIAL-MUST-NOT-APPEAR"


def mount(fstype, source, major=0, minor=0):
    return Mount(1, major, minor, "/mnt", frozenset({"rw", "relatime"}), fstype, source)


class DriveTest(support.TempDirTest):
    def setUp(self):
        super().setUp()
        self.sys = support.FakeSys(os.path.join(self.tmp, "sys"))
        self.udev = os.path.join(self.tmp, "udev")
        os.makedirs(self.udev)
        self.dev = os.path.join(self.tmp, "dev")
        os.makedirs(os.path.join(self.dev, "disk", "by-id"))
        self.commands = {}

    def machine(self):
        commands = self.commands

        class M(stalescan.Machine):
            def run(self, argv):
                return commands.get(" ".join(argv))

        return M(sysroot=self.sys.base, udev_dir=self.udev)

    def node(self, link_name, kernel_name):
        """A /dev/disk/by-id link to a kernel device node, as udev makes them."""
        path = os.path.join(self.dev, "disk", "by-id", link_name)
        os.symlink(os.path.join("..", "..", kernel_name), path)
        return path

    def assert_no_serial(self, lay):
        text = repr(lay)
        self.assertNotIn(SERIAL, text)

    def test_nvme_partition(self):
        self.sys.nvme("nvme0", "nvme0n1", "259:0", "GIGABYTE GP-AG70S2TB", "EIFM31.3", SERIAL)
        self.sys.partition("nvme0n1", "nvme0n1p2", "259:2", 2)
        lay = self.machine().layout(mount("ext4", "/dev/nvme0n1p2", 259, 2))
        self.assertEqual(lay.counters, ["nvme0n1p2"])
        self.assertEqual(lay.layers, ["partition"])
        [disk] = lay.disks
        self.assertEqual((disk.name, disk.model, disk.firmware, disk.transport), (
            "nvme0n1", "GIGABYTE GP-AG70S2TB", "EIFM31.3", "NVMe"))
        self.assertEqual(disk.size, 3907029168 * 512)
        self.assertFalse(disk.rotational)
        self.assertEqual(self.machine().temperature(disk), 42)
        self.assertEqual(lay.notes, [])
        self.assert_no_serial(lay)

    def test_ext4_on_lvm_on_dm_crypt(self):
        """The usual encrypted install: a logical volume inside a LUKS container on a partition."""
        self.sys.nvme("nvme0", "nvme0n1", "259:0", "Samsung SSD 980 PRO 1TB", "5B2QGXA7", SERIAL)
        self.sys.partition("nvme0n1", "nvme0n1p2", "259:2", 2)
        self.sys.virtual("dm-0", "254:0", ["nvme0n1p2"], dm_uuid="CRYPT-LUKS2-0123456789abcdef-luks-0123",
                         dm_name="luks-0123")
        self.sys.virtual("dm-1", "254:1", ["dm-0"], dm_uuid="LVM-abcdefABCDEF", dm_name="vg0-home")
        lay = self.machine().layout(mount("ext4", "/dev/mapper/vg0-home", 254, 1))
        self.assertEqual(lay.counters, ["dm-1"])
        self.assertEqual(lay.layers, ["LVM", "dm-crypt", "partition"])
        self.assertEqual([d.model for d in lay.disks], ["Samsung SSD 980 PRO 1TB"])
        self.assertEqual(sorted(lay.private), ["luks-0123", "vg0-home"])
        self.assertEqual(stalescan.filesystem_text(lay), "ext4 on LVM on dm-crypt on a partition")

    def test_sata_raid1_names_both_drives_with_full_model_and_firmware(self):
        """SCSI's view of a SATA drive cuts the model to 16 and the firmware to 4 characters.

        The full strings come from the IDENTIFY data that the kernel shows to
        everyone; the serial number in the same block is never decoded.
        """
        self.sys.sata(3, "sda", "8:0", "Samsung SSD 870 ", "2B6Q", "Samsung SSD 870 EVO 1TB", "SVT02B6Q", SERIAL)
        self.sys.partition("sda", "sda1", "8:1", 1)
        self.sys.sata(4, "sdb", "8:16", "CT1000MX500SSD1 ", "046 ", "CT1000MX500SSD1", "M3CR046", SERIAL)
        self.sys.partition("sdb", "sdb1", "8:17", 1)
        self.sys.virtual("md0", "9:0", ["sda1", "sdb1"], md_level="raid1")
        lay = self.machine().layout(mount("xfs", "/dev/md0", 9, 0))
        self.assertEqual(lay.layers, ["md raid1", "partition"])
        self.assertEqual([(d.model, d.firmware, d.transport) for d in lay.disks], [
            ("Samsung SSD 870 EVO 1TB", "SVT02B6Q", "SATA"), ("CT1000MX500SSD1", "M3CR046", "SATA")])
        self.assertIn("spans 2 drives", " ".join(lay.notes))
        self.assert_no_serial(lay)

    def test_sata_without_identify_data_keeps_the_scsi_view(self):
        self.sys.sata(3, "sda", "8:0", "WDC WD40EFRX-68N", "0A82", "WDC WD40EFRX-68N32N0", "82.00A82", SERIAL,
                      rotational="1")
        os.remove(self.sys.path("class/ata_device/dev3.0"))
        lay = self.machine().layout(mount("ext4", "/dev/sda", 8, 0))
        [disk] = lay.disks
        self.assertEqual((disk.model, disk.firmware), ("WDC WD40EFRX-68N", "0A82"))
        self.assertTrue(disk.rotational)
        self.assertIn("hard disk", stalescan.disk_text(disk))

    def test_usb_drive_shows_vendor_and_model(self):
        self.sys.usb("sdc", "8:32", "Samsung", "PSSD T7", "0")
        self.sys.partition("sdc", "sdc1", "8:33", 1)
        lay = self.machine().layout(mount("exfat", "/dev/sdc1", 8, 33))
        [disk] = lay.disks
        self.assertEqual((disk.model, disk.transport), ("Samsung PSSD T7", "USB"))

    def test_zfs_mirror_with_cache_device(self):
        """The pool's devices come from `zpool list -vHPp`; the L2ARC device is no place data is read from."""
        self.sys.nvme("nvme0", "nvme0n1", "259:0", "Model A", "FW-A", SERIAL)
        self.sys.partition("nvme0n1", "nvme0n1p1", "259:1", 1)
        self.sys.nvme("nvme1", "nvme1n1", "259:2", "Model B", "FW-B", SERIAL, pci="0000:03:00.0")
        self.sys.partition("nvme1n1", "nvme1n1p1", "259:3", 1)
        self.sys.sata(3, "sda", "8:0", "Cache SSD       ", "1.0 ", "Cache SSD", "1.0", SERIAL)
        self.sys.write("module/zfs/version", "2.4.4-1")
        a = self.node("nvme-Model_A_" + SERIAL + "-part1", "nvme0n1p1")
        b = self.node("nvme-Model_B_" + SERIAL + "-part1", "nvme1n1p1")
        c = self.node("ata-Cache_SSD_" + SERIAL, "sda")
        self.commands["zpool list -vHPp tank"] = (
            "tank\t2000000000000\t1500000000000\t500000000000\t-\t-\t10\t75\t1.00\tONLINE\t-\n"
            "\tmirror-0\t2000000000000\t1500000000000\t500000000000\t-\t-\t10\t75\t-\tONLINE\n"
            f"\t{a}\t-\t-\t-\t-\t-\t-\t-\t-\tONLINE\n"
            f"\t{b}\t-\t-\t-\t-\t-\t-\t-\t-\tONLINE\n"
            "cache                         -      -      -        -         -      -      -      -  -\n"
            f"\t{c}\t250000000000\t1000\t249999999000\t-\t-\t0\t0\t-\tONLINE\n")
        self.commands["zfs get -H -o value direct tank/home/alice"] = "standard\n"
        lay = self.machine().layout(mount("zfs", "tank/home/alice"))
        self.assertEqual(lay.counters, ["nvme0n1p1", "nvme1n1p1"])
        self.assertEqual([d.model for d in lay.disks], ["Model A", "Model B"])
        self.assertEqual((lay.version, lay.fill), ("2.4.4", 75))
        self.assertIn("tank/home/alice", lay.private)
        notes = " ".join(lay.notes)
        self.assertIn("L2ARC", notes)
        self.assertIn("spans 2 drives", notes)
        self.assertNotIn("O_DIRECT", notes)
        self.assert_no_serial(lay)

    def test_zfs_before_2_3_ignores_o_direct(self):
        self.sys.nvme("nvme0", "nvme0n1", "259:0", "Model A", "FW-A", SERIAL)
        self.sys.write("module/zfs/version", "2.2.2-0ubuntu9")
        a = self.node("nvme-a", "nvme0n1")
        self.commands["zpool list -vHPp rpool"] = (
            "rpool\t1000\t500\t500\t-\t-\t1\t50\t1.00\tONLINE\t-\n" f"\t{a}\t1000\t500\t500\t-\t-\t1\t50\t-\tONLINE\n")
        lay = self.machine().layout(mount("zfs", "rpool/ROOT/ubuntu"))
        self.assertEqual(lay.counters, ["nvme0n1"])
        self.assertIn("ZFS 2.2.2 ignores O_DIRECT", " ".join(lay.notes))

    def test_zfs_dataset_with_direct_disabled(self):
        self.sys.nvme("nvme0", "nvme0n1", "259:0", "Model A", "FW-A", SERIAL)
        self.sys.write("module/zfs/version", "2.3.1-1")
        a = self.node("nvme-a", "nvme0n1")
        self.commands["zpool list -vHPp rpool"] = "rpool\t1000\t500\t500\t-\t-\t1\t50\t1.00\tONLINE\t-\n" f"\t{a}\t-\n"
        self.commands["zfs get -H -o value direct rpool/data"] = "disabled\n"
        lay = self.machine().layout(mount("zfs", "rpool/data"))
        self.assertIn("direct=disabled", " ".join(lay.notes))

    def test_zfs_members_from_udev_when_zpool_cannot_be_run(self):
        """Without the zpool command, udev's record of each block device names the pool it belongs to."""
        self.sys.nvme("nvme0", "nvme0n1", "259:0", "Model A", "FW-A", SERIAL)
        self.sys.partition("nvme0n1", "nvme0n1p1", "259:1", 1)
        self.sys.partition("nvme0n1", "nvme0n1p2", "259:2", 2)
        with open(os.path.join(self.udev, "b259:1"), "w") as f:
            f.write("S:disk/by-id/x\nE:ID_FS_TYPE=zfs_member\nE:ID_FS_LABEL=tank\nE:ID_FS_UUID=123\n")
        with open(os.path.join(self.udev, "b259:2"), "w") as f:
            f.write("E:ID_FS_TYPE=zfs_member\nE:ID_FS_LABEL=other\n")
        lay = self.machine().layout(mount("zfs", "tank/data"))
        self.assertEqual(lay.counters, ["nvme0n1p1"])
        self.assertEqual([d.name for d in lay.disks], ["nvme0n1"])

    def test_btrfs_over_two_devices(self):
        self.sys.nvme("nvme0", "nvme0n1", "259:0", "Model A", "FW-A", SERIAL)
        self.sys.partition("nvme0n1", "nvme0n1p2", "259:2", 2)
        self.sys.sata(3, "sda", "8:0", "Model S         ", "1.0 ", "Model S", "1.0", SERIAL)
        self.sys.partition("sda", "sda2", "8:2", 2)
        for name in ("nvme0n1p2", "sda2"):
            self.sys.link(f"fs/btrfs/0f1e2d3c/devices/{name}", self.sys.dirs[name])
        source = os.path.join(self.dev, "nvme0n1p2")
        lay = self.machine().layout(mount("btrfs", source, 0, 45))
        self.assertEqual(lay.counters, ["nvme0n1p2", "sda2"])
        self.assertEqual(len(lay.disks), 2)

    def test_btrfs_single_device_on_dm_crypt(self):
        self.sys.nvme("nvme0", "nvme0n1", "259:0", "Model A", "FW-A", SERIAL)
        self.sys.partition("nvme0n1", "nvme0n1p2", "259:2", 2)
        self.sys.virtual("dm-0", "254:0", ["nvme0n1p2"], dm_uuid="CRYPT-LUKS2-00ff-root", dm_name="root")
        os.makedirs(os.path.join(self.dev, "mapper"))
        os.symlink("../dm-0", os.path.join(self.dev, "mapper", "root"))
        lay = self.machine().layout(mount("btrfs", os.path.join(self.dev, "mapper", "root"), 0, 30))
        self.assertEqual(lay.counters, ["dm-0"])
        self.assertEqual(lay.layers, ["dm-crypt", "partition"])

    def test_nvme_multipath_counts_on_the_path_devices(self):
        """A namespace head hands its requests to hidden path devices; its partitions count nothing.

        So the counters are those of the path devices listed under the
        head's multipath directory, while model and firmware come from the
        nvme-subsystem the head's device link points to.
        """
        sub = "devices/virtual/nvme-subsystem/nvme-subsys0"
        self.sys.write(sub + "/model", "Enterprise U.2 SSD".ljust(40))
        self.sys.write(sub + "/firmware_rev", "EFW1".ljust(8))
        self.sys.write(sub + "/serial", SERIAL)
        ctrl = "devices/pci0000:00/0000:00:06.0/0000:02:00.0/nvme/nvme0"
        self.sys.write(ctrl + "/hwmon3/temp1_input", "38000")
        self.sys.link(sub + "/nvme0", ctrl)
        head = self.sys.block(sub + "/nvme0n1", "nvme0n1", "259:0", 7501476528)
        self.sys.link(head + "/device", sub)
        path = self.sys.block(ctrl + "/nvme0c0n1", "nvme0c0n1", "259:9", 7501476528)
        self.sys.link(head + "/multipath/nvme0c0n1", path)
        self.sys.partition("nvme0n1", "nvme0n1p2", "259:2", 2)
        lay = self.machine().layout(mount("ext4", "/dev/nvme0n1p2", 259, 2))
        self.assertEqual(lay.counters, ["nvme0c0n1"])
        self.assertEqual([(d.name, d.model, d.firmware) for d in lay.disks], [("nvme0n1", "Enterprise U.2 SSD", "EFW1")])
        self.assertEqual(self.machine().temperature(lay.disks[0]), 38)
        self.assert_no_serial(lay)

    def test_dm_verity_and_dm_integrity_are_not_called_dm_crypt(self):
        """cryptsetup names them CRYPT-VERITY-... and CRYPT-INTEGRITY-..., which also start with CRYPT-."""
        self.sys.nvme("nvme0", "nvme0n1", "259:0", "Model A", "FW-A", SERIAL)
        self.sys.partition("nvme0n1", "nvme0n1p2", "259:2", 2)
        self.sys.partition("nvme0n1", "nvme0n1p3", "259:3", 3)
        self.sys.virtual("dm-0", "254:0", ["nvme0n1p2"], dm_uuid="CRYPT-VERITY-0011-root", dm_name="root")
        self.sys.virtual("dm-1", "254:1", ["nvme0n1p3"], dm_uuid="CRYPT-INTEGRITY-0022-data", dm_name="data")
        self.assertEqual(self.machine().layout(mount("ext4", "/dev/dm-0", 254, 0)).layers, ["dm-verity", "partition"])
        self.assertEqual(self.machine().layout(mount("ext4", "/dev/dm-1", 254, 1)).layers, ["dm-integrity", "partition"])

    def test_loop_device_has_no_drive_to_show(self):
        self.sys.block("devices/virtual/block/loop0", "loop0", "7:0")
        lay = self.machine().layout(mount("squashfs", "/dev/loop0", 7, 0))
        self.assertEqual(lay.disks, [])
        self.assertEqual(lay.layers, ["loop device"])
        self.assertIn("Could not tell which drive", " ".join(lay.notes))

    def test_unknown_device(self):
        lay = self.machine().layout(mount("fuse.ntfs-3g", "/dev/nonexistent"))
        self.assertEqual((lay.counters, lay.disks), ([], []))

    def test_sectors_add_up_over_the_devices(self):
        self.sys.write("class/block/a/stat", "   10 0 100 0 0 0 0 0 0 0 0")
        self.sys.write("class/block/b/stat", "   20 0 250 0 0 0 0 0 0 0 0")
        m = self.machine()
        self.assertEqual(m.sectors(["a", "b"]), 350)
        self.assertIsNone(m.sectors(["a", "missing"]))
        self.assertIsNone(m.sectors([]))


class ParseTest(unittest.TestCase):
    def test_zpool_list_classes(self):
        text = ("p\t100\t50\t50\t-\t-\t0\t50\t1.00\tONLINE\t-\n"
                "\t/dev/a\t-\n"
                "special                -      -      -\n"
                "\tmirror-1\t-\n"
                "\t/dev/b\t-\n"
                "logs                   -      -      -\n"
                "\t/dev/c\t-\n"
                "cache                  -      -      -\n"
                "\t/dev/d\t-\n"
                "spare                  -      -      -\n"
                "\t/dev/e\t-\n")
        self.assertEqual(stalescan.parse_zpool_list(text), (["/dev/a", "/dev/b"], ["/dev/d"], 50))

    def test_a_pool_may_be_called_like_a_device_class(self):
        """The pool line holds tabs, the class headers only spaces, so a pool named "cache" is still the pool."""
        text = "cache\t100\t25\t75\t-\t-\t0\t25\t1.00\tONLINE\t-\n\t/dev/a\t-\n"
        self.assertEqual(stalescan.parse_zpool_list(text), (["/dev/a"], [], 25))

    def test_ata_identify(self):
        words = support.identify_words("Samsung SSD 870 EVO 1TB", "SVT02B6Q", SERIAL)
        self.assertEqual(stalescan.parse_ata_identify(words), ("Samsung SSD 870 EVO 1TB", "SVT02B6Q"))
        self.assertIsNone(stalescan.parse_ata_identify("0000 1111"))

    def test_versions(self):
        self.assertEqual(stalescan.parse_version("2.4.4-1"), (2, 4, 4))
        self.assertEqual(stalescan.parse_version("2.2.2-0ubuntu9"), (2, 2, 2))
        self.assertEqual(stalescan.parse_version(""), ())


if __name__ == "__main__":
    unittest.main()
