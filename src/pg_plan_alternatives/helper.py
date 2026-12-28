"""
Helper classes for pg_plan_alternatives
"""

import argparse
import ctypes
import json
import os
import platform
import re
import resource
import sys
from pathlib import Path
from typing import Any, ClassVar
from urllib.parse import urlparse

import psycopg2
from elftools.dwarf.dwarf_expr import DWARFExprParser
from elftools.elf.elffile import ELFFile

from pg_plan_alternatives.dwarf_sites import find_debug_info


class BPFHelper:
    """Helper for BPF operations"""

    # The default size of the ring buffer that transfers the events from the
    # kernel to user space (in MiB, shared by all CPUs)
    DEFAULT_BUFFER_SIZE_MIB = 32

    # The BPF ring buffer is available since Linux 5.8
    RING_BUFFER_KERNEL = (5, 8)

    @staticmethod
    def buffer_size(value):
        """
        Parse the --buffer-size option. The ring buffer must consist of a
        power of two pages, so only powers of two (in MiB) are accepted.
        """
        try:
            size = int(value)
        except ValueError:
            size = 0

        if size < 1 or size & (size - 1):
            raise argparse.ArgumentTypeError(
                f"invalid buffer size {value!r}, the buffer size must be a "
                "power of two, e.g., 32, 64, or 128"
            )

        return size

    @staticmethod
    def add_buffer_size_argument(parser):
        """
        Add the --buffer-size option to the argument parser of a tool
        """
        parser.add_argument(
            "--buffer-size",
            type=BPFHelper.buffer_size,
            default=BPFHelper.DEFAULT_BUFFER_SIZE_MIB,
            metavar="MIB",
            help="size of the ring buffer for the events in MiB, a power of two "
            f"(default: {BPFHelper.DEFAULT_BUFFER_SIZE_MIB}). Use a larger buffer "
            "if events are lost.",
        )

    @staticmethod
    def buffer_pages(size_mib):
        """
        The number of pages of a ring buffer of the given size in MiB. Page
        sizes are powers of two, so the result is a power of two as well.
        """
        return size_mib * 1024 * 1024 // os.sysconf("SC_PAGE_SIZE")

    @staticmethod
    def kernel_version():
        """
        The version of the running kernel as (major, minor), or None if it
        cannot be determined
        """
        match = re.match(r"(\d+)\.(\d+)", platform.release())
        return (int(match[1]), int(match[2])) if match else None

    @staticmethod
    def create_bpf_instance(text, cflags, buffer_size, **kwargs):
        """
        Compile and load the BPF program. The size of the ring buffer (in
        MiB) is passed to the program as PAGE_CNT. If loading fails on a
        kernel without ring buffer support (older than Linux 5.8), a clear
        error is raised. The version is only checked after a failure, since
        some distributions backport the ring buffer to older kernels.
        """
        # Imported here, so the helpers (e.g., the OID resolver used by
        # visualize_plan_graph) can be used without BCC being installed.
        from bcc import BPF  # noqa: PLC0415

        cflags = [*cflags, f"-DPAGE_CNT={BPFHelper.buffer_pages(buffer_size)}"]

        try:
            return BPF(text=text, cflags=cflags, **kwargs)
        except Exception as error:
            version = BPFHelper.kernel_version()
            if version is not None and version < BPFHelper.RING_BUFFER_KERNEL:
                raise ValueError(
                    "Unable to load the BPF program. pg_plan_alternatives requires "
                    "Linux 5.8 or newer (BPF ring buffer), but the kernel is "
                    f"{platform.release()}"
                ) from error
            raise

    @staticmethod
    def enum_to_defines(enum_instance, prefix):
        """
        Convert an enum to C #define statements
        """
        defines = ""
        for item in enum_instance:
            defines += f"#define {prefix}{item.name} {item.value}\n"
        return defines

    @staticmethod
    def read_bpf_code(filename):
        """
        Read BPF C code from the bpf directory
        """
        # Get the directory where this module is located
        module_dir = Path(__file__).parent
        bpf_file = module_dir / "bpf" / filename

        if not bpf_file.exists():
            raise FileNotFoundError(f"BPF file not found: {bpf_file}")

        with open(bpf_file, encoding="utf-8") as f:
            return f.read()

    @staticmethod
    def subpath_tag_offsets(subpath_offsets: dict[str, int]) -> dict[int, int]:
        """Map Path struct tags to the offset of their child ``Path *``.

        ``subpath_offsets`` maps a Path struct name (e.g. ``MaterialPath``) to
        the offset of its child pointer. The result is keyed by the node tag
        (``T_MaterialPath``) from the loaded node tags and is used to fill the
        ``subpath_offsets`` BPF map. Structs without a node tag are skipped.
        """
        result: dict[int, int] = {}
        for struct_name, offset in subpath_offsets.items():
            try:
                node_tag = NodeTagHelper.value_from_name(f"T_{struct_name}")
            except ValueError:
                continue
            result[node_tag] = offset
        return result

    @staticmethod
    def install_tail_call(bpf, prog_array, fn_name, index=0):
        """
        Load the BPF function fn_name and store it in the program array
        prog_array, so other BPF functions can tail call it.
        """
        from bcc import BPF  # noqa: PLC0415 (see create_bpf_instance)

        function = bpf.load_func(fn_name, BPF.KPROBE)
        bpf[prog_array][ctypes.c_int(index)] = ctypes.c_int(function.fd)

    @staticmethod
    def user_functions_and_addresses(path, regex):
        """
        The functions of the binary whose symbol matches the regex as a list of
        (name, address). BCC also reads the symbols from the separate debug
        file of the binary (e.g., installed by the -dbgsym packages).
        """
        from bcc import BPF  # noqa: PLC0415 (see create_bpf_instance)

        return BPF.get_user_functions_and_addresses(path, regex)

    @staticmethod
    def symbol_regex(function):
        """
        The regex that matches the symbol of a function. With link time
        optimization, GCC renames static functions to <function>.lto_priv.<n>,
        their parameters are unchanged. Other copies are not matched: the
        parameters of .isra and .constprop clones differ, and .part and .cold
        copies are not the entry of the function.
        """
        return rf"^{re.escape(function)}(\.lto_priv\.\d+)?$"

    @staticmethod
    def raise_open_files_limit(required):
        """
        Each attached probe keeps a file descriptor open (the perf event) and
        each BPF program one more. Builds that inline a probed function at many
        places need more probes than the default limit of open files allows,
        so the soft limit is raised (up to the hard limit) if needed.
        """
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        if soft == resource.RLIM_INFINITY or soft >= required:
            return

        if hard != resource.RLIM_INFINITY and hard < required:
            raise ValueError(
                f"Attaching the probes needs about {required} open files, but "
                f"the limit is {hard} (see 'ulimit -n')"
            )

        new_soft = required if hard == resource.RLIM_INFINITY else hard
        resource.setrlimit(resource.RLIMIT_NOFILE, (new_soft, hard))


class LostEventsReporter:
    """
    Report events that are lost because the ring buffer is full. The BPF
    program counts them in the lost_events array (one u64 at index 0).
    check() is called after each poll of the ring buffer and prints a warning
    if more events were lost, summary() prints the total on exit.
    """

    def __init__(self, bpf_instance, buffer_size):
        self.bpf_instance = bpf_instance
        self.buffer_size = buffer_size
        self.reported = 0

    def lost_events(self):
        """
        The number of lost events since the start of the tool
        """
        return self.bpf_instance["lost_events"][0].value

    def check(self):
        """
        Print a warning if events were lost since the last check
        """
        total = self.lost_events()

        if total > self.reported:
            print(
                f"===> Warning: {total - self.reported} events lost because the "
                "buffer is full, the output is incomplete. Use a larger buffer, "
                f"e.g., --buffer-size {self.buffer_size * 2} (current: "
                f"{self.buffer_size} MiB)",
                file=sys.stderr,
            )
            self.reported = total

    def summary(self):
        """
        Print the total number of lost events (if any) on exit
        """
        self.check()

        if self.reported == 0:
            return

        print(
            f"===> Warning: {self.reported} events were lost in total, the plan "
            "graph is based on incomplete data",
            file=sys.stderr,
        )


class DwarfOffsetHelper:
    """Resolve struct field offsets from DWARF debug information."""

    REQUIRED_FIELDS: ClassVar[dict[str, tuple[str, str]]] = {
        "OFFSET_PATH_TYPE": ("Path", "type"),
        "OFFSET_PATH_PATHTYPE": ("Path", "pathtype"),
        "OFFSET_PATH_PARENT": ("Path", "parent"),
        "OFFSET_PATH_ROWS": ("Path", "rows"),
        "OFFSET_PATH_STARTUP_COST": ("Path", "startup_cost"),
        "OFFSET_PATH_TOTAL_COST": ("Path", "total_cost"),
        "OFFSET_RELOPTINFO_RELID": ("RelOptInfo", "relid"),
        "OFFSET_JOINPATH_JOINTYPE": ("JoinPath", "jointype"),
        "OFFSET_JOINPATH_OUTERJOINPATH": ("JoinPath", "outerjoinpath"),
        "OFFSET_JOINPATH_INNERJOINPATH": ("JoinPath", "innerjoinpath"),
        "OFFSET_RANGETBLENTRY_RTEKIND": ("RangeTblEntry", "rtekind"),
        "OFFSET_RANGETBLENTRY_RELID": ("RangeTblEntry", "relid"),
    }

    # Single-child wrapper paths: struct name -> chain of (struct, member)
    # whose offsets are summed to locate the child ``Path *``. The set of
    # structs differs between PostgreSQL versions, so missing ones are skipped.
    SUBPATH_FIELDS: ClassVar[dict[str, tuple[tuple[str, str], ...]]] = {
        "AggPath": (("AggPath", "subpath"),),
        "GatherMergePath": (("GatherMergePath", "subpath"),),
        "GatherPath": (("GatherPath", "subpath"),),
        "GroupPath": (("GroupPath", "subpath"),),
        "GroupingSetsPath": (("GroupingSetsPath", "subpath"),),
        "IncrementalSortPath": (
            ("IncrementalSortPath", "spath"),
            ("SortPath", "subpath"),
        ),
        "LimitPath": (("LimitPath", "subpath"),),
        "LockRowsPath": (("LockRowsPath", "subpath"),),
        "MaterialPath": (("MaterialPath", "subpath"),),
        "MemoizePath": (("MemoizePath", "subpath"),),
        "ProjectSetPath": (("ProjectSetPath", "subpath"),),
        "ProjectionPath": (("ProjectionPath", "subpath"),),
        "SortPath": (("SortPath", "subpath"),),
        "SubqueryScanPath": (("SubqueryScanPath", "subpath"),),
        "UniquePath": (("UniquePath", "subpath"),),
        "UpperUniquePath": (("UpperUniquePath", "subpath"),),
        "WindowAggPath": (("WindowAggPath", "subpath"),),
    }

    SUBPATH_PREFIX = "SUBPATH_"
    JOINTYPE_PREFIX = "JOINTYPE_"
    NODETAG_PREFIX = "NODETAG_"

    # The compile unit of this source file contains all needed types (it
    # creates all kinds of paths). Reading only this unit is much faster than
    # reading all units of the binary.
    TYPES_SOURCE_FILE = "pathnode.c"

    # Bump when the set of cached keys changes so old caches are re-extracted.
    CACHE_VERSION_KEY = "CACHE_VERSION"
    CACHE_VERSION = 3

    CACHE_FILE = ".pg_dwarf_cache"

    @classmethod
    def extract_offsets_from_binary(cls, binary_path: str) -> dict[str, int]:
        """Extract required offsets from DWARF debug information."""
        offsets, _cache_hit = cls.extract_offsets_from_binary_with_source(binary_path)
        return offsets

    @classmethod
    def extract_offsets_from_binary_with_source(
        cls, binary_path: str
    ) -> tuple[dict[str, int], bool]:
        """Extract offsets and return whether they came from cache."""
        if not os.path.exists(binary_path):
            raise FileNotFoundError(f"Binary not found: {binary_path}")

        cache_key = cls._make_cache_key(binary_path)
        cache_data = cls._load_cache()

        # Check if all required offsets are present in the cache and return them if so
        # otherwise, we'll need to parse the binary and update the cache.
        cached_offsets = cache_data.get(cache_key)
        if isinstance(cached_offsets, dict):
            normalized = {name: int(value) for name, value in cached_offsets.items()}
            missing_from_cache = [
                macro_name
                for macro_name in cls.REQUIRED_FIELDS
                if macro_name not in normalized
            ]
            if (
                not missing_from_cache
                and normalized.get(cls.CACHE_VERSION_KEY) == cls.CACHE_VERSION
            ):
                return (normalized, True)

        dwarf_info = cls._open_dwarf_info(binary_path)

        # Read the compile unit of TYPES_SOURCE_FILE first, all units if
        # the types are not found there (e.g., a different compiler)
        try:
            units = cls._source_units(dwarf_info, cls.TYPES_SOURCE_FILE)
            offsets = cls.map_offsets(*cls._load_dwarf_types(units))
        except ValueError:
            offsets = cls.map_offsets(
                *cls._load_dwarf_types(cls._all_units(dwarf_info))
            )

        offsets[cls.CACHE_VERSION_KEY] = cls.CACHE_VERSION

        cache_data[cache_key] = offsets
        cls._save_cache(cache_data)

        return offsets, False

    @classmethod
    def _open_dwarf_info(cls, binary_path: str) -> Any:
        """Open the DWARF debug information of the binary.

        The debug information is searched in the binary itself and in its
        separate debug file (e.g., installed by the -dbgsym packages of the
        distributions or downloaded with debuginfod, see find_debug_info()).
        """
        elf_file = find_debug_info(binary_path)

        # find_debug_info() supports the architectures of the call site
        # resolver only, the offsets can be read on all architectures
        if elf_file is None:
            elf_file = ELFFile(open(binary_path, "rb"))  # noqa: SIM115
            if not elf_file.get_section_by_name(".debug_info"):
                raise ValueError(
                    f"No DWARF debug information found for {binary_path}. Install "
                    "the debug symbols of PostgreSQL (e.g., postgresql-17-dbgsym), "
                    "use a build with debug information (-g), or download the debug "
                    "symbols of a distribution package with --debuginfod-urls"
                )

        return elf_file.get_dwarf_info()

    @classmethod
    def map_offsets(
        cls,
        struct_members: dict[str, dict[str, int]],
        enums: dict[str, dict[str, int]],
    ) -> dict[str, int]:
        """Map the struct members and enums read from DWARF to the offsets.

        Raises ValueError if a required offset or the JoinType enum is
        missing.
        """
        offsets = cls.map_required_offsets(struct_members)
        offsets.update(cls.map_subpath_offsets(struct_members))
        offsets.update(cls.map_join_types(enums))
        offsets.update(cls.map_node_tags(enums))
        return offsets

    @classmethod
    def map_required_offsets(
        cls, struct_members: dict[str, dict[str, int]]
    ) -> dict[str, int]:
        """Map required struct members to BPF offset macro names."""
        offsets: dict[str, int] = {}
        missing: list[str] = []

        for macro_name, (struct_name, field_name) in cls.REQUIRED_FIELDS.items():
            fields = struct_members.get(struct_name, {})
            value = fields.get(field_name)
            if value is None:
                missing.append(f"{struct_name}.{field_name}")
                continue
            offsets[macro_name] = value

        if missing:
            missing_s = ", ".join(sorted(missing))
            raise ValueError(f"Unable to resolve required DWARF offsets: {missing_s}")

        return offsets

    @classmethod
    def map_subpath_offsets(
        cls, struct_members: dict[str, dict[str, int]]
    ) -> dict[str, int]:
        """Resolve the child pointer offset of every known single-child Path.

        Returns ``{"SUBPATH_<Struct>": offset}``; structs (or members) missing
        from the binary are skipped.
        """
        offsets: dict[str, int] = {}
        for path_struct, chain in cls.SUBPATH_FIELDS.items():
            total = 0
            for struct_name, field_name in chain:
                value = struct_members.get(struct_name, {}).get(field_name)
                if value is None:
                    break
                total += value
            else:
                offsets[f"{cls.SUBPATH_PREFIX}{path_struct}"] = total
        return offsets

    @classmethod
    def map_join_types(cls, enums: dict[str, dict[str, int]]) -> dict[str, int]:
        """Map the JoinType enumerators to ``{"JOINTYPE_<NAME>": value}``."""
        join_types = enums.get("JoinType")
        if not join_types:
            raise ValueError("Unable to resolve the JoinType enum from DWARF")
        return {
            f"{cls.JOINTYPE_PREFIX}{name}": value for name, value in join_types.items()
        }

    @classmethod
    def map_node_tags(cls, enums: dict[str, dict[str, int]]) -> dict[str, int]:
        """Map the NodeTag enumerators to ``{"NODETAG_<T_Name>": value}``."""
        node_tags = enums.get("NodeTag")
        if not node_tags:
            raise ValueError("Unable to resolve the NodeTag enum from DWARF")
        return {
            f"{cls.NODETAG_PREFIX}{name}": value for name, value in node_tags.items()
        }

    @classmethod
    def node_tags(cls, offsets: dict[str, int]) -> dict[str, int]:
        """Return ``{name: value}`` of the NodeTag enum from resolved offsets."""
        prefix = cls.NODETAG_PREFIX
        return {
            name[len(prefix) :]: value
            for name, value in offsets.items()
            if name.startswith(prefix)
        }

    @classmethod
    def subpath_offsets(cls, offsets: dict[str, int]) -> dict[str, int]:
        """Return ``{struct_name: subpath offset}`` from resolved offsets."""
        prefix = cls.SUBPATH_PREFIX
        return {
            name[len(prefix) :]: value
            for name, value in offsets.items()
            if name.startswith(prefix)
        }

    @classmethod
    def join_type_names(cls, offsets: dict[str, int]) -> dict[int, str]:
        """Return ``{value: name}`` of the JoinType enum from resolved offsets."""
        prefix = cls.JOINTYPE_PREFIX
        return {
            value: name[len(prefix) :]
            for name, value in offsets.items()
            if name.startswith(prefix)
        }

    @classmethod
    def offsets_to_defines(cls, offsets: dict[str, int]) -> str:
        """Convert resolved offsets into C #define statements."""
        lines: list[str] = []
        for macro_name in cls.REQUIRED_FIELDS:
            lines.append(f"#define {macro_name} {offsets[macro_name]}")
        join_types = cls.join_type_names(offsets)
        lines.append(f"#define JOIN_TYPE_MAX {max(join_types)}")
        return "\n".join(lines) + "\n"

    @staticmethod
    def _decode_name(value: Any) -> str:
        """Decode a DWARF name attribute to a Python string."""
        if isinstance(value, bytes):
            return value.decode("utf-8", errors="replace")
        return str(value)

    @staticmethod
    def _normalize_struct_name(name: str) -> str:
        """Normalize struct names as they can appear as 'struct X'."""
        if name.startswith("struct "):
            return name.split(" ", 1)[1]
        return name

    @staticmethod
    def _member_offset(member_die: Any) -> int | None:
        """Extract a member offset from a DW_TAG_member DIE."""
        location = member_die.attributes.get("DW_AT_data_member_location")
        result: int | None = None

        if location is None:
            return None

        if isinstance(location.value, int):
            result = int(location.value)
        elif isinstance(location.value, (bytes, bytearray)):
            try:
                expr_parser = DWARFExprParser(member_die.dwarfinfo.structs)
                ops = expr_parser.parse_expr(location.value)
            except (ValueError, TypeError, AttributeError, IndexError):
                ops = []

            single_op = len(ops) == 1 and ops[0].op_name in {
                "DW_OP_plus_uconst",
                "DW_OP_constu",
            }
            constu_plus = (
                len(ops) == 2
                and ops[0].op_name == "DW_OP_constu"
                and ops[1].op_name == "DW_OP_plus"
            )
            if single_op or constu_plus:
                result = int(ops[0].args[0])

        return result

    @staticmethod
    def _all_units(dwarf_info: Any) -> list[Any]:
        """All compile units of the debug information.

        Includes the units of the supplementary debug file, if the debug
        information is compressed with dwz (e.g., the -dbgsym packages of
        Debian and Ubuntu), which contains types shared by several units.
        """
        units = list(dwarf_info.iter_CUs())
        supplementary = getattr(dwarf_info, "supplementary_dwarfinfo", None)
        if supplementary is not None:
            units += list(supplementary.iter_CUs())
        return units

    @classmethod
    def _source_units(cls, dwarf_info: Any, source_file: str) -> list[Any]:
        """The compile units of a source file and the units they import.

        dwz moves types that are used by several compile units into partial
        units (in the same file or in the supplementary debug file), which
        the compile units import (DW_TAG_imported_unit).
        """
        pending = []
        for cu in dwarf_info.iter_CUs():
            name = cu.get_top_DIE().attributes.get("DW_AT_name")
            if name is not None and (
                os.path.basename(cls._decode_name(name.value)) == source_file
            ):
                pending.append(cu)

        units = {}
        while pending:
            cu = pending.pop()
            key = (id(cu.dwarfinfo), cu.cu_offset)
            if key in units:
                continue
            units[key] = cu

            for die in cu.get_top_DIE().iter_children():
                if die.tag == "DW_TAG_imported_unit":
                    pending.append(die.get_DIE_from_attribute("DW_AT_import").cu)

        return list(units.values())

    @classmethod
    def _load_dwarf_types(
        cls, units: Any
    ) -> tuple[dict[str, dict[str, int]], dict[str, dict[str, int]]]:
        """Load struct member offsets and enumerators from DWARF CUs.

        Returns ``(structs, enums)``: ``{struct: {member: offset}}`` and
        ``{enum: {enumerator: value}}``.
        """
        result: dict[str, dict[str, int]] = {}
        enums: dict[str, dict[str, int]] = {}

        for cu in units:
            for die in cu.iter_DIEs():
                if die.tag == "DW_TAG_enumeration_type":
                    cls._collect_enum(die, enums)
                    continue

                if die.tag != "DW_TAG_structure_type":
                    continue

                name_attr = die.attributes.get("DW_AT_name")
                if name_attr is None:
                    continue

                struct_name = cls._normalize_struct_name(
                    cls._decode_name(name_attr.value)
                )
                if not struct_name:
                    continue

                fields: dict[str, int] = {}
                for child in die.iter_children():
                    if child.tag != "DW_TAG_member":
                        continue

                    member_name_attr = child.attributes.get("DW_AT_name")
                    if member_name_attr is None:
                        continue

                    member_name = cls._decode_name(member_name_attr.value)
                    member_offset = cls._member_offset(child)
                    if member_offset is not None:
                        fields[member_name] = member_offset

                if not fields:
                    continue

                existing = result.get(struct_name)
                if existing is None or len(fields) > len(existing):
                    result[struct_name] = fields

        return result, enums

    @classmethod
    def _collect_enum(cls, die: Any, enums: dict[str, dict[str, int]]) -> None:
        """Record the enumerators of a named DW_TAG_enumeration_type DIE."""
        name_attr = die.attributes.get("DW_AT_name")
        if name_attr is None:
            return

        values: dict[str, int] = {}
        for child in die.iter_children():
            if child.tag != "DW_TAG_enumerator":
                continue
            child_name = child.attributes.get("DW_AT_name")
            child_value = child.attributes.get("DW_AT_const_value")
            if child_name is None or child_value is None:
                continue
            if not isinstance(child_value.value, int):
                continue
            values[cls._decode_name(child_name.value)] = int(child_value.value)

        enum_name = cls._decode_name(name_attr.value)
        if values and len(values) > len(enums.get(enum_name, {})):
            enums[enum_name] = values

    @classmethod
    def _cache_file_path(cls) -> Path:
        """Get cache file path in current working directory."""
        return Path.cwd() / cls.CACHE_FILE

    @staticmethod
    def _make_cache_key(binary_path: str) -> str:
        """Build a cache key from binary identity and metadata."""
        stat_result = os.stat(binary_path)
        real_path = os.path.realpath(binary_path)
        return (
            f"{real_path}|"
            f"inode={stat_result.st_ino}|"
            f"size={stat_result.st_size}|"
            f"mtime_ns={stat_result.st_mtime_ns}"
        )

    @classmethod
    def _load_cache(cls) -> dict[str, dict[str, int]]:
        """Load cached offsets from disk."""
        cache_file = cls._cache_file_path()
        if not cache_file.exists():
            return {}

        try:
            with open(cache_file, encoding="utf-8") as fh:
                data = json.load(fh)
            if not isinstance(data, dict):
                return {}
            return data
        except (OSError, json.JSONDecodeError, TypeError, ValueError):
            return {}

    @classmethod
    def _save_cache(cls, cache_data: dict[str, dict[str, int]]) -> None:
        """Persist cached offsets to disk."""
        cache_file = cls._cache_file_path()
        try:
            with open(cache_file, "w", encoding="utf-8") as fh:
                json.dump(cache_data, fh)
        except OSError:
            pass


class NodeTagHelper:
    """
    Mappings between the names and the values of PostgreSQL's node tags

    The node tags (the NodeTag enum of the DWARF debug information) must be
    loaded via `load_from_values()` before the mappings are used.
    """

    _name_by_value: ClassVar[dict[int, str]] = {}
    _value_by_name: ClassVar[dict[str, int]] = {}

    @staticmethod
    def load_from_values(values):
        """Populate the mappings from ``{name: value}``.

        Used with the NodeTag enum of the DWARF debug information. T_Invalid
        (0) is skipped: the BPF program uses 0 for a missing child path, which
        is shown as Unknown(0). Raises ValueError if no tags are given.
        """
        if not values:
            raise ValueError("No node tags given")

        NodeTagHelper._name_by_value.clear()
        NodeTagHelper._value_by_name.clear()

        for name, value in values.items():
            if name == "T_Invalid":
                continue
            NodeTagHelper._name_by_value[value] = name
            NodeTagHelper._value_by_name[name] = value

    @staticmethod
    def name_from_value(value):
        """Return the nodetag name for a numeric value."""
        return NodeTagHelper._name_by_value.get(value, f"Unknown({value})")

    @staticmethod
    def value_from_name(name):
        """Return the numeric value for a nodetag name."""
        if name not in NodeTagHelper._value_by_name:
            raise ValueError(f"Unknown node tag {name}")
        return NodeTagHelper._value_by_name[name]


class OIDResolver:
    """Resolve PostgreSQL OIDs to human-readable names and cache results.

    The resolver connects to a live PostgreSQL database using a standard
    connection URL (e.g. ``postgres://user:pass@host:5432/db``).  During
    initialization it fetches the catalog entries and warms an in-memory
    cache so subsequent lookups are very fast.

    ``psycopg2`` is a hard requirement of the package; the resolver assumes
    the library is importable and will raise normally if not.
    """

    def __init__(self, connection_url: str):
        self.connection_url = connection_url
        self.cache: dict[str, str] = {}
        # use ``Any`` to work around missing type information for psycopg2
        self.connection: Any = None
        self.cur: Any = None
        self.connect()

    def connect(self):
        """Open the database connection and warm up the cache."""
        connection_url_parsed = urlparse(self.connection_url)
        username = connection_url_parsed.username
        password = connection_url_parsed.password
        database = connection_url_parsed.path.lstrip("/")
        hostname = connection_url_parsed.hostname
        port = connection_url_parsed.port

        try:
            # ``psycopg2`` is a hard dependency of the package.
            self.connection = psycopg2.connect(  # type: ignore[attr-defined]
                database=database,
                user=username,
                password=password,
                host=hostname,
                port=port,
            )
            self.connection.set_session(autocommit=True)
            self.cur = self.connection.cursor()

            # warm the cache so lookups are fast later
            self.fetch_all_oids()
        except psycopg2.OperationalError as error:  # type: ignore[attr-defined]
            print(f"Unable to connect to the database {self.connection_url}")
            print(f"{error}")
            sys.exit(1)

    def disconnect(self):
        """Close the database connection."""
        if self.cur:
            self.cur.close()
            self.cur = None
        if self.connection:
            self.connection.close()
            self.connection = None

    def fetch_all_oids(self):
        """Retrieve the full relation catalog and populate the cache."""
        select_stmt = """
        SELECT n.nspname, c.relname, c.oid
        FROM pg_namespace n
        JOIN pg_class c ON n.oid = c.relnamespace
        """
        self.cur.execute(select_stmt)
        for nspname, relname, oid in self.cur.fetchall():
            self.cache[str(oid)] = f"{nspname}.{relname}"

    def fetch_oid_from_db(self, oid):
        """Query the database for a single OID and cache the result."""
        select_stmt = """
        SELECT n.nspname, c.relname
        FROM pg_namespace n
        JOIN pg_class c ON n.oid = c.relnamespace
        WHERE c.oid = %s;
        """
        oid_s = str(oid)
        try:
            self.cur.execute(select_stmt, [oid_s])
            result_row = self.cur.fetchone()
            if result_row is None:
                return f"Oid {oid_s}"
            name = f"{result_row[0]}.{result_row[1]}"
            self.cache[oid_s] = name
            return name
        except psycopg2.Error as error:  # type: ignore[attr-defined]
            print(f"Error while executing SQL statement: {error}")
            print(f"pgerror: {error.pgerror}")
            print(f"pgcode: {error.pgcode}")
            return ""

    def resolve_oid(self, oid):
        """Return a human-readable name for *oid*.

        The cache is checked first; on a miss the database will be queried.
        """
        key = str(oid)
        if key in self.cache:
            return self.cache[key]
        return self.fetch_oid_from_db(oid)
