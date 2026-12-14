"""
Basic tests for pg_plan_alternatives
"""

import os
import tempfile
import textwrap
import unittest
from enum import IntEnum, auto
from pathlib import Path
from types import SimpleNamespace

from pg_plan_alternatives import __version__
from pg_plan_alternatives.helper import BPFHelper, DwarfOffsetHelper, NodeTagHelper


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
        # create a temporary nodetags file with minimal entries used in tests
        content = textwrap.dedent("""
            /* nodetags.h */
            T_Path = 1,
            T_IndexPath = 2,
            T_HashPath = 13,
        """)
        with tempfile.NamedTemporaryFile("w", delete=False) as tmp:
            tmp.write(content)
        self.tmp_name = tmp.name
        self.addCleanup(os.unlink, self.tmp_name)
        NodeTagHelper.load_from_file(self.tmp_name)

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


class TestBPFHelper(unittest.TestCase):
    """Test BPFHelper class"""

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
        content = textwrap.dedent("""
            T_SortPath = 320,
            T_MaterialPath = 311,
        """)
        with tempfile.NamedTemporaryFile("w", delete=False) as tmp:
            tmp.write(content)
        self.addCleanup(os.unlink, tmp.name)
        NodeTagHelper.load_from_file(tmp.name)

    def test_tag_offsets(self):
        result = BPFHelper.subpath_tag_offsets(
            {"MaterialPath": 72, "SortPath": 64, "UpperUniquePath": 80}
        )

        # No node tag for UpperUniquePath in nodetags.h: skipped
        self.assertEqual(result, {311: 72, 320: 64})


if __name__ == "__main__":
    unittest.main()
