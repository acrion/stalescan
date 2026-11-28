import os
import random
import unittest

import support
import stalescan
from support import DAY, MiB


class GroupTest(unittest.TestCase):
    def test_boundaries(self):
        """Each group includes its lower bound and excludes its upper one."""
        cases = [(0, 0), (13.99, 0), (14, 1), (27.9, 1), (28, 2), (55.9, 2), (56, 3), (90.9, 3), (91, 4),
                 (182.9, 4), (183, 5), (364.9, 5), (365, 6), (729.9, 6), (730, 7), (5000, 7)]
        for age, group in cases:
            self.assertEqual(stalescan.group_of(age), group, age)


class AllocateTest(unittest.TestCase):
    def test_even_split(self):
        self.assertEqual(stalescan.allocate([100] * 8, 240), [30] * 8)

    def test_small_groups_pass_their_share_on(self):
        """A group with fewer files than its share takes all of them; the others share the rest."""
        self.assertEqual(stalescan.allocate([5, 300, 300, 0, 0, 0, 0, 0], 240), [5, 118, 117, 0, 0, 0, 0, 0])

    def test_remainder_goes_to_the_youngest_groups(self):
        self.assertEqual(stalescan.allocate([100, 100, 100], 10), [4, 3, 3])

    def test_fewer_files_than_asked_for(self):
        self.assertEqual(stalescan.allocate([3, 4, 0], 240), [3, 4, 0])

    def test_nothing(self):
        self.assertEqual(stalescan.allocate([0, 0], 240), [0, 0])
        self.assertEqual(stalescan.allocate([5, 5], 0), [0, 0])

    def test_total_is_kept_whenever_the_files_suffice(self):
        rng = random.Random(3)
        for _ in range(200):
            counts = [rng.choice([0, 1, 2, 7, 30, 500]) for _ in range(8)]
            total = rng.randrange(10, 400)
            quota = stalescan.allocate(counts, total)
            self.assertEqual(sum(quota), min(total, sum(counts)), (counts, total))
            self.assertTrue(all(0 <= q <= c for q, c in zip(quota, counts)), (counts, total))


class PlanTest(unittest.TestCase):
    def test_groups_are_interleaved_and_every_slot_has_its_group(self):
        """Reading the groups one after another would let a busy minute hit a single group."""
        reservoirs = [[f"g{g}-{i}" for i in range(50)] for g in range(4)]
        queues, slots = stalescan.plan(reservoirs, [20, 20, 20, 20], random.Random(1))
        self.assertEqual(sorted(slots), sorted([0] * 20 + [1] * 20 + [2] * 20 + [3] * 20))
        self.assertNotEqual(slots, sorted(slots))
        self.assertEqual([len(q) for q in queues], [50] * 4)


class ScanTest(support.TempDirTest):
    """The walk over a real directory, with birth and modification times made up per file."""

    now = 2_000_000_000.0

    def machine(self, times, euid=None):
        test = self

        class M(stalescan.Machine):
            def now(self):
                return test.now

            def euid(self):
                return os.geteuid() if euid is None else euid

            def statx(self, path):
                return times.get(os.path.basename(path))

        return M()

    def file(self, name, size=4 * MiB, directory=None):
        path = os.path.join(directory or self.tmp, name)
        with open(path, "wb") as f:
            f.truncate(size)
        return path

    def scan(self, times, skip=(), fstype="ext4", noatime=(False, False), euid=None, capacity=100):
        st = os.stat(self.tmp)
        return stalescan.scan(self.machine(times, euid), self.tmp, st.st_dev, fstype, set(skip), 4 * MiB,
                              noatime, random.Random(1), capacity)

    def candidates(self, sc):
        return {os.path.basename(c.path): c for pool in sc.reservoirs for c in pool}

    def test_age_is_the_later_of_birth_and_modification(self):
        """A copy that kept its timestamps has an old mtime but was written at its birth."""
        self.file("copy")
        self.file("plain")
        sc = self.scan({"copy": (self.now - 10 * DAY, self.now - 400 * DAY),
                        "plain": (self.now - 100 * DAY, self.now - 100 * DAY)})
        found = self.candidates(sc)
        self.assertAlmostEqual(found["copy"].age, 10)
        self.assertEqual(found["copy"].group, 0)
        self.assertAlmostEqual(found["plain"].age, 100)
        self.assertEqual(found["plain"].group, 4)

    def test_files_changed_after_they_were_written_do_not_count(self):
        """Only files written in one go count: an mtime more than a day after the birth means a later change.

        Such a file mixes old blocks with new ones under one date, as a VM
        image or a database does; a modification within the first day still
        counts as the same writing.
        """
        self.file("changed")
        self.file("same-day")
        sc = self.scan({"changed": (self.now - 100 * DAY, self.now - 98 * DAY),
                        "same-day": (self.now - 100 * DAY, self.now - 99.5 * DAY)})
        found = self.candidates(sc)
        self.assertNotIn("changed", found)
        self.assertEqual(sc.rewritten, 1)
        self.assertAlmostEqual(found["same-day"].age, 99.5)

    def test_without_birth_time_every_file_counts_by_its_mtime(self):
        self.file("a")
        self.file("b")
        sc = self.scan({"a": (None, self.now - 50 * DAY), "b": (None, self.now - 400 * DAY)})
        found = self.candidates(sc)
        self.assertEqual(sorted(found), ["a", "b"])
        self.assertAlmostEqual(found["b"].age, 400)
        self.assertEqual(sc.no_btime, 2)

    def test_without_statx_the_mtime_of_stat_is_used(self):
        path = self.file("old")
        os.utime(path, (self.now - 30 * DAY, self.now - 30 * DAY))
        sc = self.scan({})
        self.assertAlmostEqual(self.candidates(sc)["old"].age, 30, places=3)
        self.assertEqual(sc.no_btime, 1)

    def test_files_being_written_or_from_the_future_are_left_out(self):
        self.file("fresh")
        self.file("future")
        sc = self.scan({"fresh": (self.now - 60, self.now - 60), "future": (self.now + DAY, self.now + DAY)})
        self.assertEqual(self.candidates(sc), {})
        self.assertEqual((sc.unsettled, sc.future), (1, 1))

    def test_small_files_symlinks_and_other_directories(self):
        """Files below the read size, symlinks, skipped mount points and .zfs on ZFS are not used."""
        times = {n: (self.now - 100 * DAY, self.now - 100 * DAY) for n in ("big", "small", "inner", "deep")}
        self.file("big")
        self.file("small", size=MiB)
        os.symlink(os.path.join(self.tmp, "big"), os.path.join(self.tmp, "link"))
        times["link"] = times["big"]
        mounted = os.path.join(self.tmp, "mounted")
        os.mkdir(mounted)
        self.file("inner", directory=mounted)
        snapdir = os.path.join(self.tmp, ".zfs")
        os.mkdir(snapdir)
        self.file("deep", directory=snapdir)
        found = self.candidates(self.scan(times, skip=[mounted], fstype="zfs"))
        self.assertEqual(sorted(found), ["big"])
        found = self.candidates(self.scan(times, fstype="ext4"))
        self.assertEqual(sorted(found), ["big", "deep", "inner"])

    def test_files_of_others_are_left_out_where_reading_would_write_the_access_time(self):
        """O_NOATIME works only for the owner, so a file of someone else would get a new atime.

        The test pretends to run as another user instead of creating files
        that belong to one, which would need root.
        """
        self.file("theirs")
        sub = os.path.join(self.tmp, "sub")
        os.mkdir(sub)
        self.file("inside", directory=sub)
        times = {n: (self.now - 100 * DAY, self.now - 100 * DAY) for n in ("theirs", "inside")}
        other = os.geteuid() + 1
        sc = self.scan(times, noatime=(True, True), euid=other)
        self.assertEqual(self.candidates(sc), {})
        self.assertEqual((sc.not_owned, sc.dirs_not_owned), (1, 1))
        sc = self.scan(times, noatime=(False, False), euid=other)
        self.assertEqual(sorted(self.candidates(sc)), ["inside", "theirs"])

    def test_a_file_with_several_hard_links_counts_once(self):
        """Backup trees made with rsync --link-dest hold one file under many names.

        Counted under each name, one fragmented old file could supply the
        three slow files that make a group affected all by itself.
        """
        times = {n: (self.now - 250 * DAY, self.now - 250 * DAY) for n in ("a", "b", "c", "other")}
        self.file("a")
        for d in ("daily.1", "daily.2"):
            os.mkdir(os.path.join(self.tmp, d))
        os.link(os.path.join(self.tmp, "a"), os.path.join(self.tmp, "daily.1", "b"))
        os.link(os.path.join(self.tmp, "a"), os.path.join(self.tmp, "daily.2", "c"))
        self.file("other")
        sc = self.scan(times)
        self.assertEqual(sc.seen[5], 2)
        self.assertEqual(sc.links, 2)
        self.assertEqual(len({c.ino for c in sc.reservoirs[5]}), 2)

    def test_reservoir_keeps_a_bounded_random_choice(self):
        times = {}
        for i in range(60):
            self.file(f"f{i}")
            times[f"f{i}"] = (self.now - 100 * DAY, self.now - 100 * DAY)
        sc = self.scan(times, capacity=10)
        self.assertEqual(sc.seen[4], 60)
        self.assertEqual(len(sc.reservoirs[4]), 10)
        self.assertEqual(len({c.path for c in sc.reservoirs[4]}), 10)


if __name__ == "__main__":
    unittest.main()
