"""Reading real files with O_DIRECT, and telling drive reads from cached ones by the counters."""

import os
import time
import types
import unittest

import support
import stalescan
from support import MiB


class CountingMachine(stalescan.Machine):
    """A machine whose drive counters advance by a set number of sectors with every look.

    The prober looks at the counters right before and right after each read,
    so a step of N sectors stands for a drive that delivered N * 512 bytes
    during the read.
    """

    def __init__(self, sectors_per_read, compressed=False):
        super().__init__()
        self.per_read = sectors_per_read
        self.looks = 0
        self.stored_compressed = compressed

    def sectors(self, names):
        if self.per_read is None:
            return None
        self.looks += 1
        return self.looks * self.per_read

    def compressed(self, fd, st, start, length):
        """Set by the test: ZFS reports a file's real size on disk only once its writes are synced.

        stalescan never reads files changed in the last ten minutes, but these
        tests write their files a moment before, so the real check could take
        an incompressible file for a compressed one.
        """
        return self.stored_compressed


class ProberTest(support.TempDirTest):
    def write(self, name, size):
        path = os.path.join(self.tmp, name)
        with open(path, "wb") as f:
            f.write(os.urandom(size))
            f.flush()
            os.fsync(f.fileno())
        return path

    def candidate(self, path):
        st = os.stat(path)
        return stalescan.Candidate(path, st.st_size, st.st_ino, st.st_mtime_ns, 100.0, 4)

    def prober(self, sectors_per_read=4 * 2048, nbytes=2 * MiB, compressed=False):
        return stalescan.Prober(CountingMachine(sectors_per_read, compressed), ["fake"], nbytes, noatime=True)

    def read_or_skip(self, prober, candidate, **kwargs):
        result = prober.read(candidate, **kwargs)
        if result == "no-direct":
            self.skipTest("the temporary directory does not support O_DIRECT")
        return result

    def test_reads_the_start_of_a_real_file(self):
        c = self.candidate(self.write("data", 4 * MiB))
        r = self.read_or_skip(self.prober(), c)
        self.assertIsInstance(r, stalescan.Reading)
        self.assertEqual(r.nbytes, 2 * MiB)
        self.assertGreater(r.seconds, 0)
        self.assertGreater(r.mbps, 0)

    def test_a_read_the_drive_delivered_counts(self):
        c = self.candidate(self.write("data", 4 * MiB))
        r = self.read_or_skip(self.prober(sectors_per_read=4096), c)
        self.assertEqual(r.drive_bytes, 4096 * 512)
        self.assertFalse(r.cached)

    def test_a_read_the_drive_hardly_saw_came_from_a_cache(self):
        """Less than an eighth of the bytes from the drive: the rest came from memory.

        This is how a file in the ZFS ARC shows up, even with O_DIRECT on ZFS
        2.4, and how any silent fallback to buffered reads would show up.
        """
        c = self.candidate(self.write("data", 4 * MiB))
        r = self.read_or_skip(self.prober(sectors_per_read=8), c)
        self.assertEqual(r.drive_bytes, 8 * 512)
        self.assertTrue(r.cached)

    def test_without_counters_nothing_is_called_cached(self):
        c = self.candidate(self.write("data", 4 * MiB))
        prober = self.prober(sectors_per_read=None)
        self.assertFalse(prober.counters_work)
        r = self.read_or_skip(prober, c)
        self.assertIsNone(r.drive_bytes)
        self.assertFalse(r.cached)

    def test_a_file_replaced_since_the_walk_is_not_read(self):
        path = self.write("data", 4 * MiB)
        c = self.candidate(path)
        os.remove(path)
        self.write("data", 4 * MiB)
        self.assertEqual(self.read_or_skip(self.prober(), c), "changed")

    def test_a_file_shorter_than_the_read_is_not_read(self):
        c = self.candidate(self.write("data", 4 * MiB))
        self.assertEqual(self.read_or_skip(self.prober(nbytes=8 * MiB), c), "small")

    def test_a_compressed_file_is_not_read(self):
        """The drive delivers less than a compressed file holds; its speed would not be the drive's.

        Such a read used to look like one from a cache: a texture compressed
        twenty to one got a few hundred KiB of 4 MiB from the drive.
        """
        c = self.candidate(self.write("data", 4 * MiB))
        self.assertEqual(self.read_or_skip(self.prober(compressed=True), c), "compressed")

    def test_the_last_piece_for_a_second_look(self):
        """far=True reads the end of the file, which the first read and its prefetch did not reach."""
        c = self.candidate(self.write("data", 10 * MiB))
        r = self.read_or_skip(self.prober(), c, far=True)
        self.assertIsInstance(r, stalescan.Reading)
        self.assertEqual(r.nbytes, 2 * MiB)

    def test_no_last_piece_where_it_would_overlap_the_first(self):
        c = self.candidate(self.write("data", 3 * MiB))
        self.assertEqual(self.read_or_skip(self.prober(), c, far=True), "small")

    def test_a_vanished_file_is_unreadable(self):
        path = self.write("data", 4 * MiB)
        c = self.candidate(path)
        os.remove(path)
        self.assertEqual(self.prober().read(c), "unreadable")

    def test_holes_are_not_read(self):
        """A hole reads as zeros without touching the drive, which would look like a fast file."""
        path = os.path.join(self.tmp, "sparse")
        with open(path, "wb") as f:
            f.truncate(4 * MiB)
        with open(path, "rb") as f:
            try:
                has_holes = os.lseek(f.fileno(), 0, os.SEEK_HOLE) < 4 * MiB
            except OSError:
                has_holes = False
        if not has_holes:
            self.skipTest("this filesystem does not report holes")
        self.assertEqual(self.read_or_skip(self.prober(), self.candidate(path)), "sparse")

    def test_a_piece_past_the_start_can_be_read(self):
        c = self.candidate(self.write("data", 4 * MiB))
        r = self.read_or_skip(self.prober(), c, nbytes=MiB, offset=3 * MiB)
        self.assertEqual(r.nbytes, MiB)


class CompressedTest(support.TempDirTest):
    def test_allocated_size_far_below_the_size_means_compressed(self):
        """ZFS counts the compressed size in st_blocks; below half the size, a drive read could look cached.

        A file stored in 70 % of its size still delivers more than half its
        bytes from the drive and stays in the sample.
        """
        path = os.path.join(self.tmp, "f")
        with open(path, "wb") as f:
            f.write(b"x")
        with open(path, "rb") as f:
            machine = stalescan.Machine()
            small = types.SimpleNamespace(st_size=4 * MiB, st_blocks=4 * MiB // 512 // 5)
            some = types.SimpleNamespace(st_size=4 * MiB, st_blocks=4 * MiB // 512 * 7 // 10)
            full = types.SimpleNamespace(st_size=4 * MiB, st_blocks=4 * MiB // 512 + 16)
            self.assertTrue(machine.compressed(f.fileno(), small, 0, 4 * MiB))
            self.assertFalse(machine.compressed(f.fileno(), some, 0, 4 * MiB))
            self.assertFalse(machine.compressed(f.fileno(), full, 0, 4 * MiB))

    def test_fiemap_answers_or_stays_silent(self):
        """FIEMAP is how btrfs shows compressed extents; where a filesystem lacks it, nothing is concluded."""
        path = os.path.join(self.tmp, "f")
        with open(path, "wb") as f:
            f.write(os.urandom(MiB))
            os.fsync(f.fileno())
        with open(path, "rb") as f:
            self.assertFalse(stalescan.fiemap_encoded(f.fileno(), 0, MiB))

    def test_read_chunk_follows_large_records(self):
        """ZFS reads a whole record for each O_DIRECT read that touches it, so pieces follow the record size."""
        self.assertEqual(stalescan.read_chunk(4096), MiB)
        self.assertEqual(stalescan.read_chunk(128 * 1024), MiB)
        self.assertEqual(stalescan.read_chunk(MiB), MiB)
        self.assertEqual(stalescan.read_chunk(16 * MiB), 16 * MiB)
        self.assertEqual(stalescan.read_chunk(6 * MiB), 6 * MiB)
        self.assertEqual(stalescan.read_chunk(1 << 30), MiB)
        self.assertEqual(stalescan.read_chunk(3 * MiB + 512), MiB)


class WarmUpTest(unittest.TestCase):
    def test_a_spare_file_is_read_and_taken_out_of_its_queue(self):
        read = []

        class P:
            nbytes = 4 * MiB

            def read(self, candidate, nbytes=None, offset=0):
                read.append((candidate.path, nbytes, offset))
                return stalescan.Reading(candidate, nbytes, 0.001, nbytes)

        def cand(path, group):
            return stalescan.Candidate(path, 4 * MiB, 1, 0, 1.0, group)

        queues = [[cand("a", 0), cand("b", 0)], [cand("c", 1)]]
        stalescan.warm_up(P(), queues, [1, 1])
        self.assertEqual(read, [("a", MiB, 0)])
        self.assertEqual([[c.path for c in q] for q in queues], [["b"], ["c"]])

    def test_a_spare_read_from_a_cache_did_not_wake_the_drive(self):
        read = []

        class P:
            nbytes = 4 * MiB

            def read(self, candidate, nbytes=None, offset=0):
                read.append(candidate.path)
                return stalescan.Reading(candidate, nbytes, 0.001, 0 if candidate.path == "a" else nbytes)

        def cand(path, group):
            return stalescan.Candidate(path, 4 * MiB, 1, 0, 1.0, group)

        queues = [[cand("a", 0), cand("x", 0)], [cand("b", 1), cand("y", 1)]]
        stalescan.warm_up(P(), queues, [1, 1])
        self.assertEqual(read, ["a", "b"])

    def test_without_spare_files_a_piece_past_the_measured_start_is_read(self):
        read = []

        class P:
            nbytes = 4 * MiB

            def read(self, candidate, nbytes=None, offset=0):
                read.append((candidate.path, nbytes, offset))
                return "unreadable"

        queues = [[stalescan.Candidate("small", 4 * MiB, 1, 0, 1.0, 0),
                   stalescan.Candidate("large", 9 * MiB, 1, 0, 1.0, 0)]]
        stalescan.warm_up(P(), queues, [2])
        self.assertEqual(read, [("large", MiB, 4 * MiB)])
        self.assertEqual(len(queues[0]), 2)


class StatxTest(support.TempDirTest):
    def test_statx_gives_the_modification_time_and_maybe_the_birth(self):
        """The birth time must come from its own field: the ctime field would also lie near now.

        The ctime is moved on after the birth, so that reading the wrong field
        of struct statx fails here instead of passing for the right reason.
        """
        path = os.path.join(self.tmp, "f")
        with open(path, "w") as f:
            f.write("x")
        time.sleep(1.1)
        os.chmod(path, 0o600)
        os.utime(path, (1_500_000_000, 1_500_000_000))
        times = stalescan.Machine().statx(path)
        if times is None:
            self.skipTest("statx is not available here")
        btime, mtime = times
        self.assertAlmostEqual(mtime, 1_500_000_000)
        if btime is not None:
            self.assertLess(abs(btime - time.time()), 600)
            self.assertLess(btime, os.stat(path).st_ctime - 1)


if __name__ == "__main__":
    unittest.main()
