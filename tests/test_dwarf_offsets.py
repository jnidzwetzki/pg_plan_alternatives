"""
Tests of the DWARF offset extraction with compiled binaries (like the debug
information of a PostgreSQL build or of the -dbgsym packages)
"""

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from pg_plan_alternatives.dwarf_sites import find_debug_info
from pg_plan_alternatives.helper import DwarfOffsetHelper

# The types read by the tracer, with the layout of PostgreSQL (simplified)
TYPES = """
typedef enum NodeTag {
  T_Invalid = 0,
  T_Path = 1,
  T_NestPath = 2,
  T_MergePath = 3,
  T_HashPath = 4,
  T_MaterialPath = 5,
} NodeTag;

typedef enum JoinType { JOIN_INNER, JOIN_LEFT, JOIN_FULL } JoinType;

typedef struct RelOptInfo {
  NodeTag type;
  unsigned int relid;
} RelOptInfo;

typedef struct Path {
  NodeTag type;
  NodeTag pathtype;
  RelOptInfo *parent;
  double rows;
  double startup_cost;
  double total_cost;
} Path;

typedef struct JoinPath {
  Path path;
  JoinType jointype;
  Path *outerjoinpath;
  Path *innerjoinpath;
} JoinPath;

typedef struct MaterialPath {
  Path path;
  Path *subpath;
} MaterialPath;

typedef struct RangeTblEntry {
  NodeTag type;
  int rtekind;
  unsigned int relid;
} RangeTblEntry;
"""

PATHNODE = (
    '#include "types.h"\n'
    "JoinPath join_path;\n"
    "MaterialPath material_path;\n"
    "RangeTblEntry rte;\n"
    "int main(void) { return 0; }\n"
)

# A second compile unit that uses the same types (dwz moves them into a
# partial unit that both units import)
OTHER = '#include "types.h"\nJoinPath other_join_path;\nRangeTblEntry other_rte;\n'

# The offsets of the types above (LP64)
EXPECTED = {
    "OFFSET_PATH_TYPE": 0,
    "OFFSET_PATH_PATHTYPE": 4,
    "OFFSET_PATH_PARENT": 8,
    "OFFSET_PATH_ROWS": 16,
    "OFFSET_PATH_STARTUP_COST": 24,
    "OFFSET_PATH_TOTAL_COST": 32,
    "OFFSET_RELOPTINFO_RELID": 4,
    "OFFSET_JOINPATH_JOINTYPE": 40,
    "OFFSET_JOINPATH_OUTERJOINPATH": 48,
    "OFFSET_JOINPATH_INNERJOINPATH": 56,
    "OFFSET_RANGETBLENTRY_RTEKIND": 4,
    "OFFSET_RANGETBLENTRY_RELID": 8,
    "SUBPATH_MaterialPath": 40,
    "JOINTYPE_JOIN_INNER": 0,
    "JOINTYPE_JOIN_LEFT": 1,
    "JOINTYPE_JOIN_FULL": 2,
    "NODETAG_T_Invalid": 0,
    "NODETAG_T_Path": 1,
    "NODETAG_T_NestPath": 2,
    "NODETAG_T_MergePath": 3,
    "NODETAG_T_HashPath": 4,
    "NODETAG_T_MaterialPath": 5,
    "CACHE_VERSION": DwarfOffsetHelper.CACHE_VERSION,
}


@unittest.skipUnless(shutil.which("gcc"), "needs gcc")
class DwarfOffsetTests(unittest.TestCase):
    def setUp(self):
        tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        self.directory = Path(tmpdir.name)
        (self.directory / "types.h").write_text(TYPES)
        (self.directory / "pathnode.c").write_text(PATHNODE)
        (self.directory / "allpaths.c").write_text(PATHNODE)
        (self.directory / "other.c").write_text(OTHER)

        # Do not write the cache to the working directory
        cache = mock.patch.object(
            DwarfOffsetHelper,
            "_cache_file_path",
            return_value=self.directory / DwarfOffsetHelper.CACHE_FILE,
        )
        cache.start()
        self.addCleanup(cache.stop)

    def compile(self, name, *sources):
        binary = self.directory / name
        subprocess.run(
            ["gcc", "-O2", "-g", "-o", str(binary), *sources],
            check=True,
            cwd=self.directory,
        )
        return binary

    def extract(self, binary):
        offsets, cache_hit = DwarfOffsetHelper.extract_offsets_from_binary_with_source(
            str(binary)
        )
        self.assertFalse(cache_hit)
        return offsets

    def test_source_units(self):
        """
        Only the compile unit of pathnode.c is read
        """
        binary = self.compile("postgres", "pathnode.c", "other.c")

        with mock.patch.object(
            DwarfOffsetHelper,
            "_all_units",
            side_effect=AssertionError("all units are read"),
        ):
            self.assertDictEqual(EXPECTED, self.extract(binary))

        # A second run uses the cache
        _, cache_hit = DwarfOffsetHelper.extract_offsets_from_binary_with_source(
            str(binary)
        )
        self.assertTrue(cache_hit)

    def test_all_units(self):
        """
        All compile units are read if the types are not found in the unit
        of pathnode.c (here: there is no such unit)
        """
        binary = self.compile("postgres", "allpaths.c", "other.c")
        self.assertDictEqual(EXPECTED, self.extract(binary))

    def test_separate_debug_file(self):
        """
        The debug information of a stripped binary is read from its separate
        debug file (like the -dbgsym packages)
        """
        binary = self.compile("postgres", "pathnode.c", "other.c")
        debug_file = self.directory / "postgres.debug"
        subprocess.run(
            ["objcopy", "--only-keep-debug", str(binary), str(debug_file)],
            check=True,
        )
        subprocess.run(
            [
                "objcopy",
                "--strip-debug",
                "--add-gnu-debuglink=postgres.debug",
                str(binary),
            ],
            check=True,
            cwd=self.directory,
        )

        self.assertDictEqual(EXPECTED, self.extract(binary))

        # Without the debug file (and the cached offsets)
        debug_file.unlink()
        DwarfOffsetHelper._cache_file_path().unlink()
        with self.assertRaisesRegex(ValueError, "No DWARF debug information found"):
            self.extract(binary)

    @unittest.skipUnless(shutil.which("dwz"), "needs dwz")
    def test_dwz(self):
        """
        Debug information compressed with dwz (like the -dbgsym packages of
        Debian and Ubuntu): the types are moved into partial units of a
        supplementary file, which the compile units import
        """
        binaries = [
            self.compile(f"postgres{i}", "pathnode.c", "other.c") for i in range(2)
        ]
        subprocess.run(
            ["dwz", "-m", "common.debug", "-M", "common.debug"]
            + [binary.name for binary in binaries],
            check=True,
            cwd=self.directory,
        )

        elf = find_debug_info(binaries[0])
        self.assertIsNotNone(elf.get_section_by_name(".gnu_debugaltlink"))

        dwarf_info = elf.get_dwarf_info()
        units = DwarfOffsetHelper._source_units(dwarf_info, "pathnode.c")
        self.assertIn(
            dwarf_info.supplementary_dwarfinfo, [unit.dwarfinfo for unit in units]
        )

        with mock.patch.object(
            DwarfOffsetHelper,
            "_all_units",
            side_effect=AssertionError("all units are read"),
        ):
            self.assertDictEqual(EXPECTED, self.extract(binaries[0]))


class NodeTagOffsetTests(unittest.TestCase):
    def test_node_tags(self):
        """
        The node tags are read from the NodeTag enum, which is required
        """
        enums = {"NodeTag": {"T_Path": 1, "T_NestPath": 2}}
        offsets = DwarfOffsetHelper.map_node_tags(enums)
        self.assertDictEqual({"NODETAG_T_Path": 1, "NODETAG_T_NestPath": 2}, offsets)
        self.assertDictEqual(
            {"T_Path": 1, "T_NestPath": 2}, DwarfOffsetHelper.node_tags(offsets)
        )

        with self.assertRaisesRegex(ValueError, "NodeTag"):
            DwarfOffsetHelper.map_node_tags({})

        # Node tags are no offsets
        offsets.update(DwarfOffsetHelper.map_join_types({"JoinType": {"JOIN_X": 0}}))
        self.assertDictEqual({}, DwarfOffsetHelper.subpath_offsets(offsets))


if __name__ == "__main__":
    unittest.main()
