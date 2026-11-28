import random
import unittest

import support  # noqa: F401
import stalescan
from stalescan import AFFECTED, HEALTHY, NO_VERDICT, GroupStat


def stats(*groups):
    """GroupStat per age group from (files, slow) or (files, slow, unconfirmed); missing groups are empty."""
    result = [GroupStat(g[0], g[1], 1000.0 if g[0] else None, g[2] if len(g) > 2 else 0) for g in groups]
    return result + [GroupStat() for _ in range(len(stalescan.GROUPS) - len(result))]


class JudgeTest(unittest.TestCase):
    def test_healthy(self):
        v = stalescan.judge(stats((30, 0), (30, 0), (30, 0), (30, 1), (30, 0), (30, 0)), [0], 60)
        self.assertEqual(v.code, HEALTHY)
        self.assertEqual(v.word, "healthy")
        self.assertIn("1 of 150 files older than 2 weeks are slow", v.detail)

    def test_affected_by_one_group(self):
        """Aged data concentrates in write batches: one group with three slow files of thirty is enough."""
        v = stalescan.judge(stats((30, 0), (30, 0), (30, 0), (30, 3), (30, 0), (30, 0)), [0], 60)
        self.assertEqual(v.code, AFFECTED)

    def test_affected_by_slow_files_spread_over_the_groups(self):
        """Five slow files among the old ones, at least 5 %, also count, even if no single group stands out."""
        v = stalescan.judge(stats((30, 0), (20, 2), (20, 1), (20, 1), (20, 1), (0, 0)), [0], 40)
        self.assertEqual(v.code, AFFECTED)

    def test_one_or_two_slow_files_among_thirty_do_not_count(self):
        """A healthy drive may hold a fragmented or busy file or two; the fault shows in more."""
        v = stalescan.judge(stats((30, 0), (30, 0), (30, 0), (30, 0), (30, 2), (30, 0)), [0], 60)
        self.assertEqual(v.code, HEALTHY)

    def test_slow_files_in_a_small_group_leave_the_verdict_open(self):
        """Two slow files of fifteen are too many to call healthy and too few to call affected."""
        v = stalescan.judge(stats((30, 0), (30, 0), (30, 0), (30, 0), (15, 2), (30, 0)), [0], 45)
        self.assertEqual(v.code, NO_VERDICT)
        self.assertIn("2 of 15 files aged 3-6 months", v.detail)

    def test_shares_at_the_boundary_count_exactly(self):
        """30 % against 10 % is three times as many: the comparison must not lose that to rounding."""
        v = stalescan.judge(stats((10, 1), (30, 0), (30, 0), (30, 9)), [0], 0)
        self.assertEqual(v.code, AFFECTED)

    def test_without_fresh_files_there_is_nothing_to_compare_with(self):
        v = stalescan.judge(stats((3, 0), (4, 0), (30, 0), (30, 9)), [], 30)
        self.assertEqual(v.code, NO_VERDICT)
        self.assertIn("only 7 files younger than 4 weeks", v.detail)

    def test_reference_of_two_groups_moves_the_boundary_of_old(self):
        """With the two youngest groups as reference, files of 2-4 weeks no longer count as old."""
        v = stalescan.judge(stats((4, 0), (6, 0), (30, 0), (30, 0), (30, 0)), [0, 1], 30)
        self.assertEqual(v.code, HEALTHY)
        self.assertIn("older than 4 weeks", v.detail)

    def test_busy_drive(self):
        """If more than a tenth of the fresh files read slowly, the drive was busy and nothing can be said."""
        v = stalescan.judge(stats((30, 4), (30, 0), (30, 0), (30, 20)), [0], 30)
        self.assertEqual(v.code, NO_VERDICT)
        self.assertIn("busy", v.detail)

    def test_old_files_must_be_clearly_slower_than_fresh_ones(self):
        """Three of thirty fresh files slow (10 %, not yet busy): the old ones need 30 % to count."""
        some = stalescan.judge(stats((30, 3), (30, 0), (30, 0), (30, 8), (30, 0)), [0], 30)
        self.assertNotEqual(some.code, AFFECTED)
        many = stalescan.judge(stats((30, 3), (30, 0), (30, 0), (30, 9), (30, 0)), [0], 30)
        self.assertEqual(many.code, AFFECTED)

    def test_unconfirmed_files_cannot_make_a_drive_affected(self):
        """A slow first read that no second read from the drive could check proves nothing by itself.

        Where every second read came from a cache (ZFS before 2.3), counting
        such files as slow turned other programs' delays into a verdict.
        """
        v = stalescan.judge(stats((30, 0), (30, 0), (30, 0), (30, 1, 4), (30, 0), (30, 0)), [0], 60)
        self.assertEqual(v.code, NO_VERDICT)
        self.assertIn("4 more read slowly once but could not be read a second time", v.detail)

    def test_unconfirmed_files_beside_a_clear_result_do_not_matter(self):
        affected = stalescan.judge(stats((30, 0), (30, 0), (30, 0), (30, 9, 2), (30, 0)), [0], 30)
        self.assertEqual(affected.code, AFFECTED)
        healthy = stalescan.judge(stats((30, 0), (30, 0), (30, 0), (30, 0, 1), (30, 0), (30, 0)), [0], 60)
        self.assertEqual(healthy.code, HEALTHY)

    def test_unconfirmed_fresh_files_count_against_the_reference(self):
        """In the reference they count as slow: that can only make a verdict harder, never easier."""
        v = stalescan.judge(stats((30, 0, 4), (30, 0), (30, 0), (30, 20)), [0], 30)
        self.assertEqual(v.code, NO_VERDICT)
        self.assertIn("busy", v.detail)

    def test_too_little_old_data_for_a_clean_bill(self):
        v = stalescan.judge(stats((30, 0), (30, 0), (30, 0), (30, 0)), [0], 19)
        self.assertEqual(v.code, NO_VERDICT)
        self.assertIn("only 19 of the files read are older than 3 months", v.detail)


class FakeReprober:
    """Second reads for confirm(): speeds by path, or an outcome such as "cached" or "unreadable".

    far holds what reading the last piece of a file gives; without an entry
    the file is too small for one.
    """

    def __init__(self, second, far=None):
        self.second = second
        self.far = far or {}

    def read(self, candidate, nbytes=None, offset=0, far=False):
        value = self.far.get(candidate.path, "small") if far else self.second[candidate.path]
        if value == "cached":
            return stalescan.Reading(candidate, 4_000_000, 0.001, 0)
        if isinstance(value, str):
            return value
        return stalescan.Reading(candidate, 4_000_000, 4_000_000 / value / 1e6, 4_000_000)


def reading(path, group, mbps):
    candidate = stalescan.Candidate(path, 4 * support.MiB, 1, 0, [7, 21, 42, 70, 120, 250, 500, 900][group], group)
    return stalescan.Reading(candidate, 4_000_000, 4_000_000 / mbps / 1e6, 4_000_000)


class ConfirmTest(unittest.TestCase):
    def measurement(self, readings):
        return stalescan.Measurement(readings=readings)

    def test_threshold_is_a_fifth_of_the_reference_median(self):
        rs = [reading(f"r{i}", 0, s) for i, s in enumerate([1000, 1200, 1400, 1600, 1800, 2000, 2200, 2400])]
        rs.append(reading("old", 4, 300))
        m = self.measurement(rs)
        stalescan.confirm(m, FakeReprober({"old": 290}), random.Random(1))
        self.assertEqual(m.reference, [0])
        self.assertAlmostEqual(m.threshold, 340.0)
        self.assertTrue(rs[-1].slow)
        self.assertFalse(any(r.slow for r in rs[:-1]))

    def test_a_file_that_reads_fast_the_second_time_is_not_slow(self):
        """Aged data stays slow when read again; a delay from another program does not recur."""
        rs = [reading(f"r{i}", 0, 2000) for i in range(8)] + [reading("flaky", 4, 20), reading("aged", 4, 20)]
        m = self.measurement(rs)
        stalescan.confirm(m, FakeReprober({"flaky": 1900, "aged": 18}), random.Random(1))
        self.assertEqual([r.slow for r in rs[-2:]], [False, True])
        self.assertEqual(m.fast_again, 1)
        self.assertAlmostEqual(rs[-2].second, 1900)

    def test_a_second_read_from_a_cache_tries_the_last_piece(self):
        """Where the first read filled a cache, the end of the file, as old as its start, gives the second look."""
        rs = [reading(f"r{i}", 0, 2000) for i in range(8)] + [reading("aged", 5, 20), reading("flaky", 5, 20)]
        m = self.measurement(rs)
        stalescan.confirm(m, FakeReprober({"aged": "cached", "flaky": "cached"}, far={"aged": 25, "flaky": 1800}),
                          random.Random(1))
        self.assertEqual([(r.slow, r.unconfirmed) for r in rs[-2:]], [(True, False), (False, False)])
        self.assertEqual((m.fast_again, m.unconfirmed), (1, 0))

    def test_without_a_second_read_from_the_drive_a_file_is_unconfirmed(self):
        """Neither the same piece nor the last one came from the drive: the file is neither slow nor fast."""
        rs = [reading(f"r{i}", 0, 2000) for i in range(8)] + [reading("a", 5, 20), reading("b", 5, 20)]
        m = self.measurement(rs)
        stalescan.confirm(m, FakeReprober({"a": "cached", "b": "unreadable"}, far={"b": "cached"}), random.Random(1))
        self.assertEqual([(r.slow, r.unconfirmed) for r in rs[-2:]], [(False, True), (False, True)])
        self.assertEqual((m.fast_again, m.unconfirmed), (0, 2))

    def test_two_youngest_groups_as_reference(self):
        rs = [reading(f"a{i}", 0, 1000) for i in range(3)] + [reading(f"b{i}", 1, 3000) for i in range(5)]
        m = self.measurement(rs)
        stalescan.confirm(m, FakeReprober({}), random.Random(1))
        self.assertEqual(m.reference, [0, 1])
        self.assertAlmostEqual(m.threshold, 3000 / 5)

    def test_no_reference_no_threshold(self):
        m = self.measurement([reading("x", 0, 1000), reading("y", 4, 10)])
        stalescan.confirm(m, FakeReprober({}), random.Random(1))
        self.assertEqual(m.reference, [])
        self.assertIsNone(m.threshold)
        self.assertFalse(any(r.slow for r in m.readings))

    def test_group_stats(self):
        rs = [reading("a", 0, 1000), reading("b", 0, 3000), reading("c", 3, 10), reading("d", 3, 12)]
        rs[2].slow = True
        rs[3].unconfirmed = True
        s = stalescan.group_stats(rs)
        self.assertEqual((s[0].files, s[0].slow, s[0].median), (2, 0, 2000))
        self.assertEqual((s[3].files, s[3].slow, s[3].unconfirmed, s[3].median), (2, 1, 1, 11))
        self.assertEqual((s[1].files, s[1].median), (0, None))


if __name__ == "__main__":
    unittest.main()
