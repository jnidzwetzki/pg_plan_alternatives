"""
Basic tests for pg_plan_alternatives
"""

import argparse
import os
import tempfile
import unittest
from enum import IntEnum, auto
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from pg_plan_alternatives import __version__
from pg_plan_alternatives.helper import (
    BPFHelper,
    DwarfOffsetHelper,
    LostEventsReporter,
    NodeTagHelper,
)


class TestVersion(unittest.TestCase):
    """Test version information"""

    def test_version_exists(self):
        """Test that version is defined"""
        self.assertIsNotNone(__version__)
        self.assertIsInstance(__version__, str)
        self.assertTrue(len(__version__) > 0)


class TestPathTypeHelper(unittest.TestCase):
    """Test PathTypeHelper class"""

    def setUp(self):
        NodeTagHelper.load_from_values(
            {"T_Path": 1, "T_IndexPath": 2, "T_HashPath": 13}
        )

    def test_path_type_to_str(self):
        """Test path type to string conversion"""
        self.assertEqual(NodeTagHelper.name_from_value(1), "T_Path")
        self.assertEqual(NodeTagHelper.name_from_value(2), "T_IndexPath")
        self.assertEqual(NodeTagHelper.name_from_value(13), "T_HashPath")

    def test_path_type_to_str_unknown(self):
        """Test unknown path type"""
        result = NodeTagHelper.name_from_value(999)
        self.assertTrue(result.startswith("Unknown"))

    def test_path_type_to_int(self):
        """Test path type name to int conversion"""
        self.assertEqual(NodeTagHelper.value_from_name("T_Path"), 1)
        self.assertEqual(NodeTagHelper.value_from_name("T_IndexPath"), 2)
        self.assertEqual(NodeTagHelper.value_from_name("T_HashPath"), 13)

    def test_path_type_to_int_invalid(self):
        """Test invalid path type name"""
        with self.assertRaises(ValueError):
            NodeTagHelper.value_from_name("InvalidPath")

    def test_load_from_values(self):
        """Node tags from the NodeTag enum of the debug information"""
        NodeTagHelper.load_from_values(
            {"T_Invalid": 0, "T_Path": 279, "T_NestPath": 295}
        )

        self.assertEqual(NodeTagHelper.name_from_value(295), "T_NestPath")
        self.assertEqual(NodeTagHelper.value_from_name("T_Path"), 279)

        # 0 is a missing child path
        self.assertEqual(NodeTagHelper.name_from_value(0), "Unknown(0)")

        # The previously loaded tags are replaced
        with self.assertRaises(ValueError):
            NodeTagHelper.value_from_name("T_IndexPath")

        with self.assertRaises(ValueError):
            NodeTagHelper.load_from_values({})


class TestBPFHelper(unittest.TestCase):
    """Test BPFHelper class"""

    def test_symbol_regex(self):
        """Symbols of functions, renamed by link time optimization as well"""
        regex = BPFHelper.symbol_regex("set_rel_pathlist")

        for symbol in ("set_rel_pathlist", "set_rel_pathlist.lto_priv.0"):
            self.assertRegex(symbol, regex)

        for symbol in (
            "set_rel_pathlist_hook",
            "set_rel_pathlist.cold",
            "set_rel_pathlist.part.0",
            "set_rel_pathlist.isra.0",
        ):
            self.assertNotRegex(symbol, regex)

    def test_enum_to_defines(self):
        """Test enum to defines conversion"""

        class TestEnum(IntEnum):
            FIRST = auto()
            SECOND = auto()

        result = BPFHelper.enum_to_defines(TestEnum, "TEST_")
        self.assertIn("#define TEST_FIRST 1", result)
        self.assertIn("#define TEST_SECOND 2", result)


def _fake_die(tag, children=(), **attributes):
    """Build a minimal stand-in for a pyelftools DIE."""
    return SimpleNamespace(
        tag=tag,
        attributes={
            name: SimpleNamespace(value=value) for name, value in attributes.items()
        },
        iter_children=lambda: iter(children),
    )


JOIN_TYPES_PG18 = {
    "JOIN_INNER": 0,
    "JOIN_LEFT": 1,
    "JOIN_FULL": 2,
    "JOIN_RIGHT": 3,
    "JOIN_SEMI": 4,
    "JOIN_ANTI": 5,
    "JOIN_RIGHT_SEMI": 6,
    "JOIN_RIGHT_ANTI": 7,
    "JOIN_UNIQUE_OUTER": 8,
    "JOIN_UNIQUE_INNER": 9,
}


class TestDwarfOffsetHelper(unittest.TestCase):
    """Test DWARF offset helper mapping utilities."""

    def _valid_struct_members(self):
        return {
            "Path": {
                "type": 0,
                "pathtype": 4,
                "parent": 8,
                "rows": 40,
                "startup_cost": 48,
                "total_cost": 56,
            },
            "ProjectionPath": {"subpath": 64},
            "SortPath": {"subpath": 64},
            "AggPath": {"subpath": 72},
            "RelOptInfo": {"relid": 112},
            "JoinPath": {"jointype": 72, "outerjoinpath": 80, "innerjoinpath": 88},
            "RangeTblEntry": {"rtekind": 24, "relid": 28},
        }

    def test_map_required_offsets(self):
        offsets = DwarfOffsetHelper.map_required_offsets(self._valid_struct_members())

        self.assertEqual(offsets["OFFSET_PATH_TYPE"], 0)
        self.assertEqual(offsets["OFFSET_PATH_PATHTYPE"], 4)
        self.assertEqual(offsets["OFFSET_RELOPTINFO_RELID"], 112)
        self.assertEqual(offsets["OFFSET_RANGETBLENTRY_RELID"], 28)

    def test_map_required_offsets_missing_field(self):
        struct_members = self._valid_struct_members()
        del struct_members["JoinPath"]["innerjoinpath"]

        with self.assertRaises(ValueError) as exc:
            DwarfOffsetHelper.map_required_offsets(struct_members)

        self.assertIn("JoinPath.innerjoinpath", str(exc.exception))

    def test_offsets_to_defines(self):
        offsets = DwarfOffsetHelper.map_required_offsets(self._valid_struct_members())
        offsets.update(DwarfOffsetHelper.map_join_types({"JoinType": JOIN_TYPES_PG18}))
        defines = DwarfOffsetHelper.offsets_to_defines(offsets)

        self.assertIn("#define OFFSET_PATH_TYPE 0", defines)
        self.assertIn("#define OFFSET_PATH_PATHTYPE 4", defines)
        self.assertIn("#define OFFSET_JOINPATH_OUTERJOINPATH 80", defines)
        self.assertIn("#define OFFSET_RANGETBLENTRY_RTEKIND 24", defines)
        self.assertIn("#define JOIN_TYPE_MAX 9", defines)

    def test_map_subpath_offsets(self):
        struct_members = {
            "MaterialPath": {"path": 0, "subpath": 72},
            "SortPath": {"path": 0, "subpath": 64},
            "IncrementalSortPath": {"spath": 0, "nPresortedCols": 72},
            # Member chain incomplete: no "subpath" member
            "LimitPath": {"path": 0},
        }

        offsets = DwarfOffsetHelper.map_subpath_offsets(struct_members)
        subpaths = DwarfOffsetHelper.subpath_offsets(offsets)

        self.assertEqual(subpaths["MaterialPath"], 72)
        self.assertEqual(subpaths["SortPath"], 64)
        # IncrementalSortPath embeds SortPath: spath offset + SortPath.subpath
        self.assertEqual(subpaths["IncrementalSortPath"], 64)
        # Missing structs (e.g. UpperUniquePath on newer versions) are skipped
        self.assertNotIn("LimitPath", subpaths)
        self.assertNotIn("UpperUniquePath", subpaths)

    def test_subpath_offsets_ignore_other_keys(self):
        offsets = DwarfOffsetHelper.map_required_offsets(self._valid_struct_members())
        offsets.update(DwarfOffsetHelper.map_join_types({"JoinType": JOIN_TYPES_PG18}))
        self.assertEqual(DwarfOffsetHelper.subpath_offsets(offsets), {})

    def test_map_join_types(self):
        offsets = DwarfOffsetHelper.map_join_types({"JoinType": JOIN_TYPES_PG18})
        names = DwarfOffsetHelper.join_type_names(offsets)

        self.assertEqual(names[6], "JOIN_RIGHT_SEMI")
        self.assertEqual(names[9], "JOIN_UNIQUE_INNER")
        self.assertEqual(len(names), 10)

    def test_map_join_types_missing(self):
        with self.assertRaises(ValueError):
            DwarfOffsetHelper.map_join_types({})

    def test_collect_enum(self):
        enumerators = [
            _fake_die(
                "DW_TAG_enumerator", DW_AT_name=b"JOIN_INNER", DW_AT_const_value=0
            ),
            _fake_die(
                "DW_TAG_enumerator", DW_AT_name=b"JOIN_LEFT", DW_AT_const_value=1
            ),
            _fake_die("DW_TAG_member", DW_AT_name=b"ignored"),
        ]
        die = _fake_die("DW_TAG_enumeration_type", enumerators, DW_AT_name=b"JoinType")
        anonymous = _fake_die("DW_TAG_enumeration_type", enumerators)

        enums = {}
        DwarfOffsetHelper._collect_enum(die, enums)
        DwarfOffsetHelper._collect_enum(anonymous, enums)

        self.assertEqual(enums, {"JoinType": {"JOIN_INNER": 0, "JOIN_LEFT": 1}})

    def test_cache_key_changes_with_mtime(self):
        with tempfile.NamedTemporaryFile("w", delete=False) as tmp_file:
            tmp_file.write("abc")
            tmp_path = tmp_file.name

        try:
            first_key = DwarfOffsetHelper._make_cache_key(tmp_path)
            current_mtime = os.stat(tmp_path).st_mtime
            os.utime(tmp_path, (current_mtime + 1, current_mtime + 1))
            second_key = DwarfOffsetHelper._make_cache_key(tmp_path)
            self.assertNotEqual(first_key, second_key)
        finally:
            os.unlink(tmp_path)

    def test_cache_load_save_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            current_dir = os.getcwd()
            os.chdir(tmp_dir)

            try:
                data = {
                    "k1": {
                        "OFFSET_PATH_PATHTYPE": 4,
                        "OFFSET_PATH_PARENT": 8,
                    }
                }
                DwarfOffsetHelper._save_cache(data)
                loaded = DwarfOffsetHelper._load_cache()
                self.assertEqual(loaded, data)

                cache_file = Path(tmp_dir) / DwarfOffsetHelper.CACHE_FILE
                self.assertTrue(cache_file.exists())
            finally:
                os.chdir(current_dir)


class TestSubpathTagOffsets(unittest.TestCase):
    """Test mapping of subpath offsets to node tags for the BPF map."""

    def setUp(self):
        NodeTagHelper.load_from_values({"T_SortPath": 320, "T_MaterialPath": 311})

    def test_tag_offsets(self):
        result = BPFHelper.subpath_tag_offsets(
            {"MaterialPath": 72, "SortPath": 64, "UpperUniquePath": 80}
        )

        # No node tag for UpperUniquePath: skipped
        self.assertEqual(result, {311: 72, 320: 64})


class TestRingBuffer(unittest.TestCase):
    """Test the ring buffer helpers."""

    def test_buffer_size(self):
        """The buffer size (in MiB) must be a power of two"""
        for value in ("1", "32", "256"):
            self.assertEqual(int(value), BPFHelper.buffer_size(value))

        for value in ("0", "-1", "3", "48", "abc", ""):
            with self.assertRaisesRegex(argparse.ArgumentTypeError, "power of two"):
                BPFHelper.buffer_size(value)

    def test_buffer_size_argument(self):
        """The --buffer-size option has a default and rejects invalid values"""
        parser = argparse.ArgumentParser()
        BPFHelper.add_buffer_size_argument(parser)

        self.assertEqual(
            BPFHelper.DEFAULT_BUFFER_SIZE_MIB, parser.parse_args([]).buffer_size
        )
        self.assertEqual(64, parser.parse_args(["--buffer-size", "64"]).buffer_size)

        with mock.patch("sys.stderr"), self.assertRaises(SystemExit):
            parser.parse_args(["--buffer-size", "48"])

    def test_buffer_pages(self):
        """The buffer size in MiB is converted into pages of the system"""
        sysconf = "pg_plan_alternatives.helper.os.sysconf"

        with mock.patch(sysconf, return_value=4096):
            self.assertEqual(8192, BPFHelper.buffer_pages(32))
            self.assertEqual(256, BPFHelper.buffer_pages(1))

        # arm64 kernels with 64K pages
        with mock.patch(sysconf, return_value=65536):
            self.assertEqual(512, BPFHelper.buffer_pages(32))

    def test_create_bpf_instance(self):
        """PAGE_CNT is passed to the program, old kernels are explained"""
        module = "pg_plan_alternatives.helper"
        bcc = mock.Mock()

        with (
            mock.patch.dict("sys.modules", {"bcc": bcc}),
            mock.patch(f"{module}.os.sysconf", return_value=4096),
        ):
            BPFHelper.create_bpf_instance("text", ["-O2"], 32)
        bcc.BPF.assert_called_once_with(text="text", cflags=["-O2", "-DPAGE_CNT=8192"])

        # Loading fails on an old kernel
        bcc.BPF.side_effect = Exception("map error")
        with (
            mock.patch.dict("sys.modules", {"bcc": bcc}),
            mock.patch(f"{module}.platform.release", return_value="5.4.0-42-generic"),
            self.assertRaisesRegex(ValueError, "requires Linux 5.8 or newer"),
        ):
            BPFHelper.create_bpf_instance("text", [], 32)

        # Loading fails on a new kernel: the original error is raised
        with (
            mock.patch.dict("sys.modules", {"bcc": bcc}),
            mock.patch(f"{module}.platform.release", return_value="6.12.0-amd64"),
            self.assertRaisesRegex(Exception, "map error"),
        ):
            BPFHelper.create_bpf_instance("text", [], 32)

    def test_install_tail_call(self):
        """The function is loaded and stored in the program array"""
        bcc = mock.Mock()
        prog_array = mock.MagicMock()
        bpf = mock.MagicMock()
        bpf.load_func.return_value = mock.Mock(fd=42)
        bpf.__getitem__.return_value = prog_array

        with mock.patch.dict("sys.modules", {"bcc": bcc}):
            BPFHelper.install_tail_call(bpf, "steps", "step_fn")

        bpf.load_func.assert_called_once_with("step_fn", bcc.BPF.KPROBE)
        bpf.__getitem__.assert_called_once_with("steps")
        key, value = prog_array.__setitem__.call_args.args
        self.assertEqual((0, 42), (key.value, value.value))

    def test_kernel_version(self):
        """Parse the version of the running kernel"""
        release = "pg_plan_alternatives.helper.platform.release"

        with mock.patch(release, return_value="6.12.117+deb13-amd64"):
            self.assertEqual((6, 12), BPFHelper.kernel_version())

        with mock.patch(release, return_value="4.18.0-553.el8_10.x86_64"):
            self.assertEqual((4, 18), BPFHelper.kernel_version())

        with mock.patch(release, return_value="unknown"):
            self.assertIsNone(BPFHelper.kernel_version())

    def test_lost_events_reporter(self):
        """Lost events are reported once per increase and in total on exit"""
        lost = mock.Mock(value=0)
        reporter = LostEventsReporter({"lost_events": {0: lost}}, 32)

        with mock.patch("builtins.print") as output:
            # No lost events, no warning
            reporter.check()
            reporter.summary()
            output.assert_not_called()

            # Lost events are reported with a larger buffer size as hint
            lost.value = 5
            reporter.check()
            self.assertEqual(1, output.call_count)
            message = output.call_args.args[0]
            self.assertIn("5 events lost", message)
            self.assertIn("--buffer-size 64", message)
            self.assertIn("current: 32 MiB", message)

            # Unchanged: no new warning
            reporter.check()
            self.assertEqual(1, output.call_count)

            # Only the new lost events are reported
            lost.value = 7
            reporter.check()
            self.assertEqual(2, output.call_count)
            self.assertIn("2 events lost", output.call_args.args[0])

            # The total is printed on exit
            reporter.summary()
            self.assertEqual(3, output.call_count)
            self.assertIn("7 events were lost in total", output.call_args.args[0])


if __name__ == "__main__":
    unittest.main()
