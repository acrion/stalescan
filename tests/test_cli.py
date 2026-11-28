"""Whole runs: a real walk over sparse files whose ages, drive and read speeds are made up."""

import contextlib
import io
import os
import re
import unittest

import support
import stalescan
from support import FakeMachine, make_files, run_main

GROUP_AGES = [7, 21, 42, 70, 120, 250, 500, 900]


def flat(text):
    """The text with every run of whitespace as one space, so that wrapped lines do not matter."""
    return " ".join(text.split())


def spec(per_group=40, kinds_by_age=None):
    """per_group plain files for each age group; kinds_by_age replaces the kinds of some groups."""
    result = {age: [""] * per_group for age in GROUP_AGES}
    result.update(kinds_by_age or {})
    return result


class RunTest(support.TempDirTest):
    def setUp(self):
        super().setUp()
        self.root = os.path.join(self.tmp, "home")
        os.mkdir(self.root)

    def run_tool(self, argv=(), **machine_args):
        machine = FakeMachine(self.root, **machine_args)
        code, out, err = run_main(["--seed", "7", *argv, self.root], machine)
        return code, out, err, machine

    def table(self, out):
        """Files, median and slow share per age group as printed."""
        rows = {}
        for label, _, _ in stalescan.GROUPS:
            match = re.search(rf"^{re.escape(label)}\s+(\d+)\s+(\S+)\s+(\S+)", out, re.M)
            rows[label] = match.groups()
        return rows

    def test_healthy_drive(self):
        make_files(self.root, spec())
        code, out, err, _ = self.run_tool()
        self.assertEqual(code, stalescan.HEALTHY, out)
        self.assertIn("Verdict: no sign of the fault.", out)
        rows = self.table(out)
        self.assertEqual({r[0] for r in rows.values()}, {"30"})
        self.assertEqual({r[2] for r in rows.values()}, {"0%"})
        self.assertIn("Drive:       Example SSD 1TB, firmware EXFW1.0, 1.0 TB, NVMe", out)
        self.assertIn("Temperature: 40 C at the start, 46 C at the end", out)
        self.assertIn("Filesystem:  ext4 on dm-crypt on a partition, 57% full", out)
        self.assertEqual(err, "")

    def test_affected_drive(self):
        """Three of ten files of 8-13 weeks and older read at 15 MB/s, as aged data does."""
        aged = ["slow" if i % 10 < 3 else "" for i in range(40)]
        make_files(self.root, spec(kinds_by_age={age: aged for age in (70, 120, 250, 500, 900)}))
        code, out, _, _ = self.run_tool()
        self.assertEqual(code, stalescan.AFFECTED, out)
        self.assertIn("Verdict: affected.", out)
        rows = self.table(out)
        self.assertEqual(rows["< 2 weeks"][2], "0%")
        self.assertNotEqual(rows["8-13 weeks"][2], "0%")

    def test_the_sample_is_spread_over_the_age_groups(self):
        """Most files are young here, as on most disks; a random sample would hardly contain old ones."""
        make_files(self.root, {7: [""] * 400, 21: [""] * 10, 120: [""] * 25, 900: [""] * 300})
        code, out, _, _ = self.run_tool(["--files", "80"])
        rows = self.table(out)
        self.assertEqual([rows[label][0] for label in ("< 2 weeks", "2-4 weeks", "3-6 months", "> 2 years")],
                         ["24", "10", "23", "23"])

    def test_paths_only_on_request(self):
        make_files(self.root, spec(per_group=12))
        code, out, _, _ = self.run_tool()
        self.assertNotIn(self.root, out)
        self.assertNotIn("secretpool", out)
        self.assertNotIn("luks-secret", out)
        code, out, _, _ = self.run_tool(["--paths"])
        self.assertIn(os.path.join(self.root, "7d-"), out)
        self.assertIn("secretpool/home/alice", out)

    def test_report_block(self):
        aged = ["slow" if i % 10 < 3 else "" for i in range(40)]
        make_files(self.root, spec(kinds_by_age={age: aged for age in (120, 250)}))
        code, out, _, _ = self.run_tool(["--report"])
        self.assertEqual(code, stalescan.AFFECTED)
        lines = out.splitlines()
        self.assertEqual(lines[0], f"stalescan-report: {stalescan.REPORT_FORMAT}")
        self.assertTrue(all(re.fullmatch(r"[a-z0-9_+\-]+: .*|[a-z0-9_+\-]+:", line) for line in lines), out)
        values = dict(line.split(": ", 1) for line in lines if ": " in line)
        self.assertEqual(values["version"], stalescan.__version__)
        self.assertEqual(values["model"], "Example SSD 1TB")
        self.assertEqual(values["firmware"], "EXFW1.0")
        self.assertEqual(values["size_gb"], "1000")
        self.assertEqual(values["filesystem"], "ext4")
        self.assertEqual(values["layers"], "dm-crypt, partition")
        self.assertEqual(values["fill_percent"], "57")
        self.assertEqual((values["temperature_start_c"], values["temperature_end_c"]), ("40", "46"))
        self.assertEqual(values["kernel"], "6.1.0-[host]")
        self.assertEqual(values["verdict"], "affected")
        self.assertEqual(values["exit_code"], "1")
        self.assertEqual(values["reference"], "0-2w")
        self.assertRegex(values["group_3-6m"], r"^files=30 median_mbps=\d+ slow=\d+ unconfirmed=0$")
        self.assertEqual(values["unconfirmed"], "0")
        self.assertNotIn("Drive:", out)

    def test_report_holds_no_path_host_name_or_private_names(self):
        """Reports end up in public issues: nothing in them may point at a person or a machine."""
        make_files(self.root, spec(per_group=12, kinds_by_age={120: ["slow", "flaky", "cached", "rw"] * 3}))
        code, out, _, _ = self.run_tool(["--report"])
        for secret in (self.root, self.tmp, "secrethost42", "secretpool", "luks-secret", "alice"):
            self.assertNotIn(secret, out)

    def test_files_changed_later_do_not_count(self):
        make_files(self.root, spec(per_group=12, kinds_by_age={120: ["rw"] * 12}))
        code, out, _, _ = self.run_tool()
        self.assertEqual(self.table(out)["3-6 months"][0], "0")
        self.assertIn("files changed after they were written do not count (12 of them)", flat(out))

    def test_without_birth_times_every_file_counts_with_a_note(self):
        make_files(self.root, spec(per_group=12, kinds_by_age={120: ["rw"] * 12}))
        code, out, _, _ = self.run_tool(btime=False)
        self.assertEqual(self.table(out)["3-6 months"][0], "12")
        self.assertIn("Without a birth time, a file counts", flat(out))
        self.assertIn("This applies to 96 files.", flat(out))
        self.assertNotIn("4 MiB written in one go", flat(out))

    def test_cached_reads_are_left_out_and_replaced(self):
        """A read the drive did not deliver says nothing about the drive; another file of the group takes its place."""
        make_files(self.root, spec(per_group=40, kinds_by_age={7: ["cached"] * 20 + [""] * 40}))
        code, out, _, _ = self.run_tool()
        self.assertEqual(self.table(out)["< 2 weeks"][0], "30")
        self.assertRegex(flat(out), r"\d+ reads came from a cache, not from the drive, and were left out")

    def test_all_fresh_files_cached_leaves_no_reference(self):
        make_files(self.root, spec(per_group=12, kinds_by_age={7: ["cached"] * 12, 21: ["cached"] * 12}))
        code, out, _, _ = self.run_tool()
        self.assertEqual(code, stalescan.NO_VERDICT)
        self.assertIn("Verdict: none.", out)
        self.assertIn("files younger than 4 weeks", flat(out))

    def test_a_slow_first_read_that_is_fast_the_second_time_is_not_slow(self):
        make_files(self.root, spec(per_group=40, kinds_by_age={120: ["flaky"] * 40}))
        code, out, _, _ = self.run_tool()
        self.assertEqual(code, stalescan.HEALTHY, out)
        self.assertEqual(self.table(out)["3-6 months"][2], "0%")
        self.assertIn("30 files read slowly once but fast on a second read", flat(out))

    def test_busy_reference_gives_no_verdict(self):
        fresh = ["slow" if i % 4 == 0 else "" for i in range(40)]
        make_files(self.root, spec(kinds_by_age={7: fresh}))
        code, out, _, _ = self.run_tool()
        self.assertEqual(code, stalescan.NO_VERDICT)
        self.assertIn("busy", flat(out))

    def test_without_counters_the_run_says_so(self):
        make_files(self.root, spec(per_group=12))
        code, out, _, _ = self.run_tool(counters_work=False)
        self.assertIn("read counters are not available", flat(out))

    def test_a_start_directory_of_someone_else_is_not_listed(self):
        """Listing a directory updates its access time, and O_NOATIME works only for the owner."""
        make_files(self.root, spec(per_group=2))

        class Stranger(FakeMachine):
            def euid(self):
                return os.geteuid() + 1

        code, out, _ = run_main(["--seed", "7", self.root], Stranger(self.root))
        self.assertEqual(code, stalescan.NO_VERDICT)
        self.assertIn("directory is not yours and the filesystem updates access times", flat(out))
        code, out, _ = run_main(["--seed", "7", self.root], Stranger(self.root, options="rw,noatime"))
        self.assertEqual(code, stalescan.NO_VERDICT)
        self.assertIn("files younger than 4 weeks", flat(out))

    def test_birth_times_in_the_report(self):
        make_files(self.root, spec(per_group=12))
        values = dict(line.split(": ", 1) for line in self.run_tool(["--report"])[1].splitlines())
        self.assertEqual(values["birth_times"], "yes")
        values = dict(line.split(": ", 1) for line in self.run_tool(["--report"], btime=False)[1].splitlines())
        self.assertEqual(values["birth_times"], "no")
        sc = stalescan.Scan([], [], considered=10, no_btime=3)
        self.assertEqual(stalescan.birth_times(sc), "partly")

    def test_a_closed_pipe_ends_the_run_quietly(self):
        """`stalescan | head -3` closes the pipe early; that is no internal error."""
        make_files(self.root, spec(per_group=2))

        class ClosedPipe(io.StringIO):
            def write(self, text):
                raise BrokenPipeError()

        with open(os.path.join(self.tmp, "stdout"), "w") as stdout, contextlib.redirect_stdout(stdout):
            err = io.StringIO()
            code = stalescan.main([self.root], machine=FakeMachine(self.root), out=ClosedPipe(), err=err)
        self.assertEqual(code, stalescan.ERROR)
        self.assertEqual(err.getvalue(), "")

    def test_a_fuse_filesystem_is_read_only_where_it_cannot_write_access_times(self):
        """ntfs-3g keeps access times itself and ignores O_NOATIME: reading would write to the drive.

        Measured on an NTFS image mounted with ntfs-3g: an O_DIRECT|O_NOATIME
        read set the access time, and it was still there after a remount.
        """
        make_files(self.root, spec(per_group=12))
        code, out, _, machine = self.run_tool(fstype="fuseblk")
        self.assertEqual(code, stalescan.NO_VERDICT)
        self.assertIn("FUSE program that keeps access times itself", flat(out))
        self.assertIsNone(machine.last_prober)
        code, out, _, machine = self.run_tool(fstype="fuseblk", options="rw,noatime")
        self.assertIsNotNone(machine.last_prober)
        self.assertNotIn("FUSE", out)

    def test_a_loop_device_is_not_measured(self):
        """Behind a loop device lies a file whose reads may come from the page cache of another filesystem."""
        make_files(self.root, spec(per_group=12))
        code, out, _, machine = self.run_tool(layers=["loop device"])
        self.assertEqual(code, stalescan.NO_VERDICT)
        self.assertIn("on a loop device", flat(out))
        self.assertIsNone(machine.last_prober)

    def test_without_counters_a_caching_filesystem_gives_no_verdict(self):
        """Without the counters a ZFS ARC hit looks like a drive read, and fresh files are the ones cached.

        A reference made fast by the cache would let healthy old files count
        as slow, so there is no verdict at all.
        """
        make_files(self.root, spec(per_group=12))
        code, out, _, machine = self.run_tool(fstype="zfs", counters_work=False)
        self.assertEqual(code, stalescan.NO_VERDICT)
        self.assertIn("read counters are not available, and this filesystem may serve", flat(out))
        self.assertEqual(machine.last_prober.reads, {})
        self.assertEqual(self.run_tool(fstype="ext4", counters_work=False)[0], stalescan.HEALTHY)

    def test_counters_that_never_move_are_named_as_such(self):
        """Partitions of an NVMe multipath head, or iostats switched off, show no reads at all."""
        make_files(self.root, spec(per_group=12))
        code, out, _, _ = self.run_tool(unmoved=True)
        self.assertEqual(code, stalescan.NO_VERDICT)
        self.assertIn("read counters did not move during the whole run", flat(out))
        self.assertNotIn("reads came from a cache", flat(out))

    def test_compressed_files_are_left_out_with_a_note(self):
        make_files(self.root, spec(per_group=40, kinds_by_age={120: ["compressed"] * 10 + [""] * 30}))
        code, out, _, _ = self.run_tool()
        self.assertEqual(self.table(out)["3-6 months"][0], "30")
        self.assertRegex(flat(out), r"\b([2-9]|10) files stored compressed were left out")

    def test_slow_files_that_only_a_cache_reads_again_stay_unconfirmed(self):
        """On ZFS before 2.3 the first read fills the ARC, and a small file has no second piece to read."""
        make_files(self.root, spec(per_group=40, kinds_by_age={120: ["stuck"] * 6 + [""] * 34}))
        code, out, _, _ = self.run_tool(["--report"])
        values = dict(line.split(": ", 1) for line in out.splitlines() if ": " in line)
        self.assertEqual(code, stalescan.NO_VERDICT)
        self.assertRegex(values["group_3-6m"], r"slow=0 unconfirmed=[1-6]$")
        self.assertIn("could not be read a second time from the drive", values["verdict_detail"])

    def test_notes_count_one_thing_in_the_singular(self):
        make_files(self.root, spec(per_group=40, kinds_by_age={120: ["flaky"] + [""] * 39}))
        code, out, _, _ = self.run_tool()
        self.assertIn("1 file read slowly once but fast on a second read", flat(out))
        self.assertEqual(stalescan.count(1, "read") + " " + stalescan.were(1), "1 read was")

    def test_host_name_is_masked_as_a_word_only(self):
        """The kernel string may carry the host name; a name that is part of a longer word stays."""
        self.assertEqual(stalescan.mask_host("6.1.0-box", "box.lan"), "6.1.0-[host]")
        self.assertEqual(stalescan.mask_host("6.18.6-arch1-1", "arch"), "6.18.6-arch1-1")
        self.assertEqual(stalescan.mask_host("6.1.0-my-pc", "my-pc"), "6.1.0-[host]")
        self.assertEqual(stalescan.mask_host("6.1.0-PC", "pc"), "6.1.0-[host]")
        self.assertEqual(stalescan.mask_host("6.1.0-1-amd64", ""), "6.1.0-1-amd64")

    def test_network_filesystem_is_not_measured(self):
        make_files(self.root, spec(per_group=2))
        code, out, _, machine = self.run_tool(fstype="nfs4")
        self.assertEqual(code, stalescan.NO_VERDICT)
        self.assertIn("network filesystem", flat(out))
        self.assertIsNone(machine.last_prober)

    def test_no_large_files(self):
        code, out, _, _ = self.run_tool()
        self.assertEqual(code, stalescan.NO_VERDICT)
        self.assertIn("no files of at least 4 MiB", flat(out))

    def test_same_seed_same_sample(self):
        make_files(self.root, spec(per_group=60))
        first = self.run_tool(["--paths"])[1]
        second = self.run_tool(["--paths"])[1]
        self.assertEqual(first, second)


class ArgumentTest(support.TempDirTest):
    def test_version(self):
        printed = io.StringIO()
        with self.assertRaises(SystemExit) as raised, contextlib.redirect_stdout(printed):
            run_main(["--version"], None)
        self.assertEqual(raised.exception.code, 0)
        self.assertEqual(printed.getvalue(), f"stalescan {stalescan.__version__}\n")

    def test_bad_arguments_exit_with_2(self):
        for argv in (["--files", "3"], ["--mib", "0"], ["--nonsense"]):
            with self.assertRaises(SystemExit) as raised, contextlib.redirect_stderr(io.StringIO()):
                run_main(argv, None)
            self.assertEqual(raised.exception.code, stalescan.ERROR, argv)

    def test_missing_directory(self):
        code, out, err = run_main([os.path.join(self.tmp, "nowhere")], FakeMachine(self.tmp))
        self.assertEqual(code, stalescan.ERROR)
        self.assertIn("No such file or directory", err)

    def test_a_file_is_not_a_directory(self):
        path = os.path.join(self.tmp, "f")
        open(path, "w").close()
        code, out, err = run_main([path], FakeMachine(self.tmp))
        self.assertEqual(code, stalescan.ERROR)
        self.assertIn("not a directory", err)

    def test_an_internal_error_is_not_mistaken_for_a_verdict(self):
        """Python exits with 1 on an uncaught exception, which here would read as "affected"."""
        class Broken(FakeMachine):
            def layout(self, mount):
                raise RuntimeError("boom")

        code, out, err = run_main([self.tmp], Broken(self.tmp))
        self.assertEqual(code, stalescan.ERROR)
        self.assertIn("internal error", err)


if __name__ == "__main__":
    unittest.main()
