#!/usr/bin/env python3
#
# PostgreSQL Plan Alternatives Tracer
#
# This tool traces all query plans that are considered by PostgreSQL
# during query planning, not just the final chosen plan.
#
# It instruments the add_path() function using eBPF and UProbes.
###############################################

import argparse
import json
import os
import struct
import sys
from datetime import datetime
from enum import IntEnum, auto
from typing import ClassVar

from pg_plan_alternatives import __version__
from pg_plan_alternatives.helper import (
    BPFHelper,
    DwarfOffsetHelper,
    LostEventsReporter,
    NodeTagHelper,
)

EXAMPLES = """
usage examples:
# Trace PostgreSQL binary and output all considered plans
pg_plan_alternatives -x /usr/lib/postgresql/16/bin/postgres -n /path/to/nodetags.h

# Trace specific PID
pg_plan_alternatives -x /usr/lib/postgresql/16/bin/postgres -p 1234 -n /path/to/nodetags.h

# Trace multiple PIDs
pg_plan_alternatives -x /usr/lib/postgresql/16/bin/postgres -p 1234 -p 5678 -n /path/to/nodetags.h

# Output in JSON format
pg_plan_alternatives -x /usr/lib/postgresql/16/bin/postgres -p 1234 -j -n /path/to/nodetags.h

# Write output to file
pg_plan_alternatives -x /usr/lib/postgresql/16/bin/postgres -p 1234 -o plans.json -n /path/to/nodetags.h

# Be verbose
pg_plan_alternatives -x /usr/lib/postgresql/16/bin/postgres -p 1234 -v -n /path/to/nodetags.h
"""


class TraceEvents(IntEnum):
    """Events to trace"""

    ADD_PATH = auto()
    CREATE_PLAN = auto()


parser = argparse.ArgumentParser(
    description="PostgreSQL Plan Alternatives Tracer - Shows all query plans considered during planning",
    formatter_class=argparse.RawDescriptionHelpFormatter,
    epilog=EXAMPLES,
)
parser.add_argument(
    "-V",
    "--version",
    action="version",
    version=f"{parser.prog} ({__version__})",
)
parser.add_argument("-v", "--verbose", action="store_true", help="be verbose")
parser.add_argument(
    "-j", "--json", action="store_true", help="generate output as JSON data"
)
parser.add_argument(
    "-p",
    "--pid",
    type=int,
    nargs="+",
    action="extend",
    dest="pids",
    metavar="PID",
    help="the pid(s) to trace",
)
parser.add_argument(
    "-x",
    "--exec",
    type=str,
    required=True,
    metavar="PATH",
    help="the path to the PostgreSQL binary",
)
parser.add_argument(
    "-n",
    "--nodetags",
    type=str,
    required=True,
    metavar="PATH",
    help="path to nodetags.h file (required)",
)
parser.add_argument(
    "-o",
    "--output",
    type=str,
    metavar="FILE",
    help="output file (default: stdout)",
)
BPFHelper.add_buffer_size_argument(parser)
parser.add_argument(
    "--dry-run",
    action="store_true",
    help="show planned actions (attach targets, files) but do not perform tracing",
)


class PlanAlternativesTracer:
    """Main tracer class"""

    JOIN_PATH_TYPES: ClassVar[set[str]] = {"T_NestLoop", "T_MergeJoin", "T_HashJoin"}

    def __init__(self, args):
        self.args = args
        self.bpf = None
        self.lost_events = None
        self.output_file = None
        self.plans_by_query = {}
        self.query_counter = 0
        # JoinType value -> name, resolved from DWARF (differs per PG version)
        self.join_type_names = {}

    def __del__(self):
        if self.output_file:
            self.output_file.close()

    def log(self, message):
        """Print a message to stderr if verbose mode is enabled"""
        if self.args.verbose:
            print(message, file=sys.stderr)

    def output(self, message):
        """Output a message to stdout or file"""
        if self.output_file:
            self.output_file.write(message + "\n")
            self.output_file.flush()
        else:
            print(message)

    def setup_bpf(self):
        """Setup BPF program"""
        self.log(
            "Setting up BPF program and determining struct offsets (this might take some time).."
        )

        # Read BPF C code
        bpf_code = BPFHelper.read_bpf_code("pg_plan_alternatives.c")

        # Replace __DEFINES__ with enum definitions
        defines = BPFHelper.enum_to_defines(TraceEvents, "EVENT_")

        # Inject the JoinPath struct tags used by BPF-side path decoding.
        # Missing tags are assigned a sentinel that cannot match real NodeTags.
        nodetag_names = [
            "T_NestPath",
            "T_MergePath",
            "T_HashPath",
        ]
        for nodetag_name in nodetag_names:
            try:
                nodetag_value = NodeTagHelper.value_from_name(nodetag_name)
            except ValueError:
                nodetag_value = 0xFFFFFFFF
            defines += f"#define NODETAG_{nodetag_name} {nodetag_value}\n"

        bpf_code = bpf_code.replace("__DEFINES__", defines)

        # Resolve struct offsets from DWARF debug information
        try:
            offsets, cache_hit = (
                DwarfOffsetHelper.extract_offsets_from_binary_with_source(
                    self.args.exec
                )
            )
        except (FileNotFoundError, RuntimeError, ValueError) as e:
            print(f"Error extracting DWARF offsets: {e}", file=sys.stderr)
            print(
                "Make sure the PostgreSQL binary contains DWARF debug symbols",
                file=sys.stderr,
            )
            sys.exit(1)

        offset_defines = DwarfOffsetHelper.offsets_to_defines(offsets)
        bpf_code = bpf_code.replace("__OFFSETS__", offset_defines)

        self.join_type_names = DwarfOffsetHelper.join_type_names(offsets)

        self.log("BPF program code prepared")
        if cache_hit:
            self.log("DWARF offsets loaded from cache (.pg_dwarf_cache)")
        else:
            self.log("DWARF offsets extracted from binary and cached (.pg_dwarf_cache)")

        if self.args.verbose:
            for key, value in offsets.items():
                self.log(f"DWARF offset {key}={value}")

        # Initialize BPF and compile the program optimized for size
        try:
            self.bpf = BPFHelper.create_bpf_instance(
                bpf_code, ["-O2", "-Os"], self.args.buffer_size
            )
        except ValueError as e:
            print(f"Error: {e}", file=sys.stderr)
            sys.exit(1)

        # Tell the BPF program where single-child paths keep their subpath
        subpath_table = self.bpf["subpath_offsets"]
        tag_offsets = BPFHelper.subpath_tag_offsets(
            DwarfOffsetHelper.subpath_offsets(offsets)
        )
        for node_tag, offset in tag_offsets.items():
            subpath_table[subpath_table.Key(node_tag)] = subpath_table.Leaf(offset)

        # The chosen path tree is walked by tail calls to bpf_create_plan_step
        BPFHelper.install_tail_call(
            self.bpf, "create_plan_steps", "bpf_create_plan_step"
        )

        # Attach uprobes
        self.log(f"Attaching to binary: {self.args.exec}")

        functions = [
            ("set_rel_pathlist", "bpf_set_rel_pathlist"),
            ("add_path", "bpf_add_path"),
            ("create_plan", "bpf_create_plan"),
        ]

        try:
            BPFHelper.attach_uprobes(self.bpf, self.args.exec, functions)
            self.log("Successfully attached uprobes")
        except (OSError, RuntimeError) as e:
            print(f"Error attaching uprobes: {e}", file=sys.stderr)
            print(
                "Make sure the PostgreSQL binary has debug symbols and the functions exist",
                file=sys.stderr,
            )
            sys.exit(1)

        # Receive the events via the ring buffer
        self.bpf["planevents"].open_ring_buffer(self.handle_event)
        self.lost_events = LostEventsReporter(self.bpf, self.args.buffer_size)

    def init(self):
        """Initialize tracer: compile/load BPF and attach probes."""
        self.setup_bpf()

    def handle_event(self, _ctx, data, _size):  # noqa: PLR0912, PLR0915
        """Handle a plan event from BPF"""
        event = self.bpf["planevents"].event(data)

        # Filter by PID if specified
        if self.args.pids and event.pid not in self.args.pids:
            return

        timestamp = event.timestamp
        pid = event.pid
        event_type = event.event_type

        # Decode costs from raw double bits (u64) to Python floats
        try:
            startup_cost = struct.unpack(
                "<d", int(event.startup_cost).to_bytes(8, "little")
            )[0]
        except (struct.error, OverflowError, ValueError, TypeError):
            startup_cost = float(event.startup_cost)

        try:
            total_cost = struct.unpack(
                "<d", int(event.total_cost).to_bytes(8, "little")
            )[0]
        except (struct.error, OverflowError, ValueError, TypeError):
            total_cost = float(event.total_cost)

        path_node_type_str = NodeTagHelper.name_from_value(event.path_node_type)
        path_type_str = NodeTagHelper.name_from_value(event.path_type)

        if path_type_str in self.JOIN_PATH_TYPES:
            join_type_str = self.join_type_names.get(
                event.join_type, f"Unknown({event.join_type})"
            )
        else:
            join_type_str = "N/A"

        # Decode rows estimate (was sent as raw double bits)
        try:
            rows_val = struct.unpack("<d", int(event.rows).to_bytes(8, "little"))[0]
            # rows are typically an estimate; present as integer when possible
            rows = int(rows_val)
        except (struct.error, OverflowError, ValueError, TypeError):
            rows = int(event.rows)

        output_data = {
            "timestamp": timestamp,
            "pid": pid,
            "event_type": TraceEvents(event_type).name,
            "path_node_type": int(event.path_node_type),
            "path_node_type_name": path_node_type_str,
            "path_type": path_type_str,
            "path_ptr": int(event.path_ptr),
            "parent_rel_ptr": int(event.parent_rel_ptr),
            "outer_path_ptr": int(event.outer_path_ptr),
            "inner_path_ptr": int(event.inner_path_ptr),
            "outer_path_type": int(event.outer_path_type),
            "inner_path_type": int(event.inner_path_type),
            "outer_path_type_name": NodeTagHelper.name_from_value(
                event.outer_path_type
            ),
            "inner_path_type_name": NodeTagHelper.name_from_value(
                event.inner_path_type
            ),
            "startup_cost": startup_cost,
            "total_cost": total_cost,
            "rows": rows,
            "parent_rti": event.parent_relid,
            "parent_rel_oid": event.relid,
            "join_type": event.join_type,
            "join_type_name": join_type_str,
            "inner_rti": event.inner_relid,
            "outer_rti": event.outer_relid,
            "inner_rel_oid": event.inner_rel_oid,
            "outer_rel_oid": event.outer_rel_oid,
        }

        if self.args.json:
            self.output(json.dumps(output_data))
        else:
            # Human-readable output
            event_name = TraceEvents(event_type).name
            time_str = datetime.fromtimestamp(timestamp / 1e9).strftime("%H:%M:%S.%f")[
                :-3
            ]

            if event_type == TraceEvents.ADD_PATH:
                rel_extra = ""
                if event.parent_relid:
                    rel_extra += f", parent_rti={event.parent_relid}"
                if event.relid:
                    rel_extra += f", parent_oid={event.relid}"
                if path_type_str in self.JOIN_PATH_TYPES:
                    rel_extra += f", join={join_type_str}"
                if event.outer_relid:
                    rel_extra += f", outer_rti={event.outer_relid}"
                if event.outer_rel_oid:
                    rel_extra += f", outer_oid={event.outer_rel_oid}"
                if event.inner_relid:
                    rel_extra += f", inner_rti={event.inner_relid}"
                if event.inner_rel_oid:
                    rel_extra += f", inner_oid={event.inner_rel_oid}"
                msg = (
                    f"[{time_str}] [PID {pid}] ADD_PATH: {path_type_str} [{path_node_type_str}] "
                    f"(startup={startup_cost:.2f}, total={total_cost:.2f}, rows={rows}{rel_extra})"
                )
            elif event_type == TraceEvents.CREATE_PLAN:
                msg = (
                    f"[{time_str}] [PID {pid}] CREATE_PLAN: {path_type_str} [{path_node_type_str}] "
                    f"(startup={startup_cost:.2f}, total={total_cost:.2f}) [CHOSEN]"
                )
            else:
                msg = f"[{time_str}] [PID {pid}] {event_name}: {path_type_str}"

            self.output(msg)

        # CREATE_PLAN child paths are emitted directly by eBPF probe.

    def report_truncated_create_plans(self):
        """Log how many chosen plan trees were too large to trace completely."""
        truncated = self.bpf["create_plan_truncated"][0].value
        if truncated:
            self.log(
                f"Warning: {truncated} chosen plan tree(s) exceeded the traversal "
                "limit; their CREATE_PLAN events are incomplete"
            )

    def run(self):
        """Main run loop"""
        # Open output file if specified
        if self.args.output:
            try:
                # Opening for long-lived use; using a context manager here would
                # close the file immediately.
                self.output_file = open(self.args.output, "w", encoding="utf-8")  # noqa: SIM115
            except OSError as e:
                print(f"Error opening output file: {e}", file=sys.stderr)
                sys.exit(1)

        try:
            self.log("Tracing plan alternatives... Hit Ctrl-C to end.")

            # Print header
            if not self.args.json:
                self.output("=" * 80)
                self.output("PostgreSQL Plan Alternatives Tracer")
                self.output(f"Binary: {self.args.exec}")
                if self.args.pids:
                    self.output(f"PIDs: {', '.join(map(str, self.args.pids))}")
                else:
                    self.output("Tracing all PostgreSQL processes")
                self.output("=" * 80)

            # Poll for events
            while True:
                self.bpf.ring_buffer_poll(timeout=1000)
                self.lost_events.check()
        except KeyboardInterrupt:
            self.log("\nDetaching...")
            self.report_truncated_create_plans()
            self.lost_events.summary()
        finally:
            if self.output_file:
                try:
                    self.output_file.close()
                finally:
                    self.output_file = None


def main():
    """Main entry point"""
    args = parser.parse_args()

    # Check if running as root
    if os.geteuid() != 0:
        print("Error: This tool requires root privileges to use eBPF", file=sys.stderr)
        print("Please run with sudo", file=sys.stderr)
        sys.exit(1)

    # Check if binary exists
    if not os.path.exists(args.exec):
        print(f"Error: Binary not found: {args.exec}", file=sys.stderr)
        sys.exit(1)

    # Check nodetags file exists and load it
    if not os.path.exists(args.nodetags):
        print(f"Error: nodetags file not found: {args.nodetags}", file=sys.stderr)
        sys.exit(1)

    try:
        NodeTagHelper.load_from_file(args.nodetags)
    except (FileNotFoundError, ValueError) as e:
        print(f"Error loading nodetags file: {e}", file=sys.stderr)
        sys.exit(1)

    # Create tracer and initialize (compile/load BPF and attach probes)
    tracer = PlanAlternativesTracer(args)
    tracer.init()

    if not args.dry_run:
        tracer.run()


if __name__ == "__main__":
    main()
