"""
Probes for the traced PostgreSQL functions, which work with optimized builds
(e.g., the packages of the Linux distributions)

A function is probed on its symbol (a uprobe) and, if DWARF debug
information is available, at its copies that are not covered by the symbol
(see dwarf_sites.py): inlined copies and copies without a symbol (e.g., a
static function in a stripped binary whose debug symbols are not
installed). Functions that are inlined completely (no symbol) are probed at
their copies only.

Adapted from pg-lock-tracer (src/pg_lock_tracer/probes.py), which traces
the returns of functions as well.
"""

import re
import struct
import sys
from typing import NamedTuple

from pg_plan_alternatives.dwarf_sites import (
    DwarfSiteResolver,
    find_debug_info,
    render_sites,
)
from pg_plan_alternatives.helper import BPFHelper


def _plural(count, singular, plural):
    return singular if count == 1 else plural


def _print(message):
    # The events can be written to stdout, so messages go to stderr
    print(message, file=sys.stderr)


class Probe(NamedTuple):
    """
    A probe at the entry of a PostgreSQL function. The probe is implemented
    in the BPF program as a handler (handle_*) that receives the function
    parameters listed in args as (DWARF parameter name, C type) and a
    wrapper (bpf_*) that reads them according to the calling convention. The
    source_file is used to find the copies of the function in the DWARF
    debug information.
    """

    function: str
    bpf_fn: str
    source_file: str
    args: tuple[tuple[str, str], ...] = ()

    @property
    def handler(self):
        return "handle_" + self.bpf_fn.removeprefix("bpf_")


class ProbeSites:
    """
    Resolve and attach the probes of PostgreSQL functions. resolve() returns
    the BPF code of the probes at the copies of the functions (which replaces
    the __SITE_PROBES__ placeholder of the BPF program), attach() attaches
    all probes after the BPF program is compiled.
    """

    def __init__(self, path, verbose):
        self.path = path
        self.verbose = verbose

        # Map: function name -> addresses of its symbols
        self.symbols = {}

        # The probes at the copies as (BPF function name, address)
        self.site_probes = []

        # Map: address of a copy -> name of the function
        self.site_functions = {}

    def resolve_symbols(self, probes):
        """
        Resolve the symbols of the probed functions (e.g., set_rel_pathlist,
        or set_rel_pathlist.lto_priv.0 with link time optimization)
        """
        self.symbols = {}

        for probe in probes:
            self.symbols[probe.function] = {
                address
                for _, address in BPFHelper.user_functions_and_addresses(
                    self.path, BPFHelper.symbol_regex(probe.function)
                )
            }

            if not self.symbols[probe.function] and self.verbose:
                _print(
                    f"===> Function {probe.function} not found in the symbols of "
                    "the binary (probably inlined or a stripped static "
                    "function), using the DWARF debug information"
                )

    def resolve(self, probes):
        """
        Find the copies of the probed functions that are not covered by a
        probe on the function symbol (e.g., inlined copies of the function) in
        the DWARF debug information. Returns the BPF code of the probes for
        these copies.
        """
        sites = []

        # Resolve the symbols first, this is fast
        self.resolve_symbols(probes)

        debug_info = find_debug_info(self.path)

        if debug_info is None:
            if self.verbose:
                _print(
                    f"===> No usable debug information found for {self.path} "
                    "(e.g., an unsupported architecture), inlined copies of "
                    "the functions are not traced"
                )
        else:
            if self.verbose:
                _print(
                    "===> Searching the DWARF debug information for copies of "
                    "the probed functions"
                )
            resolver = DwarfSiteResolver(debug_info, self.path)

        self.site_functions = {}

        for probe in probes:
            symbol_addresses = self.symbols[probe.function]

            probe_sites = []
            if debug_info is not None:
                all_sites = resolver.find_sites(
                    probe.function, probe.source_file, probe.args
                )
                covered = symbol_addresses | self.partial_copies(
                    debug_info, probe.function
                )
                probe_sites = [
                    site for site in all_sites if site.address not in covered
                ]

            if not symbol_addresses and not probe_sites:
                if debug_info is None:
                    raise ValueError(
                        f"Unable to locate function {probe.function} in "
                        f"{self.path}. Install the debug symbols of PostgreSQL "
                        "(e.g., postgresql-17-dbgsym), use a build with debug "
                        "information (-g), or use --debuginfod-urls"
                    )
                raise ValueError(
                    f"Unable to locate function {probe.function} in "
                    f"{self.path} or its debug information"
                )

            if self.verbose:
                ProbeSites.print_probe_details(
                    probe, symbol_addresses, probe_sites, debug_info is not None
                )
            elif any(site.kind == "inlined" for site in probe_sites) or any(
                site.unavailable_args for site in probe_sites
            ):
                ProbeSites.print_call_sites(probe, symbol_addresses, probe_sites)

            sites.extend((site, probe.handler) for site in probe_sites)
            self.site_functions.update(
                (site.address, probe.function) for site in probe_sites
            )

        site_probes, self.site_probes = render_sites(sites)
        return site_probes

    @staticmethod
    def partial_copies(debug_info, function):
        """
        The addresses of the partial copies of a function. With partial
        inlining, GCC inlines the beginning of a function (e.g., a check
        whether there is anything to do) into the callers, which call the
        rest of the function (function.part.N). The rest looks like an
        out-of-line copy in the DWARF debug information, but probing it would
        report a call that is already reported by the inlined copy again.

        The symbols are read from the debug information, since BCC does not
        find them if the debug information was downloaded with debuginfod.
        """
        symbols = debug_info.get_section_by_name(".symtab")
        if symbols is None:
            return set()

        # Find the names in the string table and then the symbols that refer
        # to them. A name can be stored as the end of a longer name. Iterating
        # over the symbols with pyelftools takes several seconds for PostgreSQL.
        name_offsets = {
            match.start()
            for match in re.finditer(
                rb"%s\.part\.\d+(?=\x00)" % re.escape(function).encode(),
                symbols.stringtable.data(),
            )
        }
        if not name_offsets:
            return set()

        # Elf64_Sym: st_name, st_info, st_other, st_shndx, st_value, st_size
        # (all supported architectures have 64 bit)
        layout = ("<" if debug_info.little_endian else ">") + "IBBHQQ"
        return {
            value
            for name, _, _, _, value, _ in struct.iter_unpack(layout, symbols.data())
            if name in name_offsets
        }

    @staticmethod
    def print_call_sites(probe, symbol_addresses, sites):
        """
        Print a summary of how a function is probed, e.g., 'add_path: probed
        on its symbol and at 2 inlined copies'
        """
        unavailable = {}
        for site in sites:
            for arg in site.unavailable_args:
                unavailable[arg] = unavailable.get(arg, 0) + 1

        # Copies are inlined copies or clones (e.g., add_path.isra.0)
        inlined = "inlined " if all(site.kind == "inlined" for site in sites) else ""
        copies = f"{len(sites)} {inlined}{_plural(len(sites), 'copy', 'copies')}"

        if symbol_addresses:
            summary = f"===> {probe.function}: probed on its symbol and at {copies}"
        else:
            summary = f"===> {probe.function}: no symbol, probed at {copies}"

        if unavailable:
            details = ", ".join(
                f"{arg} unknown at {count} {_plural(count, 'copy', 'copies')}"
                for arg, count in unavailable.items()
            )
            summary += f" ({details})"

        _print(summary)

    @staticmethod
    def print_probe_details(probe, symbol_addresses, sites, debug_info):
        """
        Print how a function is probed: on its symbol and/or at its copies,
        and where the parameters are read from
        """
        _print(f"{probe.function} ({probe.source_file}):")

        if symbol_addresses:
            addresses = ", ".join(
                f"{address:#x}" for address in sorted(symbol_addresses)
            )
            _print(
                f"  probe on the symbol at {addresses} "
                "(parameters from the calling convention)"
            )
        else:
            _print("  no symbol")

        for site in sites:
            copy = "inlined copy" if site.kind == "inlined" else "copy"

            if site.kind == "inlined":
                if site.caller:
                    copy += f" in {site.caller}"
                if site.via:
                    copy += f" (via {', '.join(site.via)})"

            details = ", ".join(
                f"{name} from {location.describe(site.caller, site.arch)}"
                for name, _, location in site.args
            )
            details = f": {details}" if details else ""
            _print(f"  probe on the {copy} at {site.address:#x}{details}")

        if not sites:
            if debug_info:
                _print("  no other copies")
            else:
                _print("  other copies unknown (no debug information)")

    def attach(self, bpf_instance, probes):
        """
        Attach the probes on the symbols and at the copies found by resolve()
        """
        # Two file descriptors per probe (BPF program and perf event), plus
        # the descriptors used otherwise
        count = sum(map(len, self.symbols.values())) + len(self.site_probes)
        BPFHelper.raise_open_files_limit(2 * count + 256)

        for probe in probes:
            for address in sorted(self.symbols.get(probe.function, ())):
                bpf_instance.attach_uprobe(
                    name=self.path, addr=address, fn_name=probe.bpf_fn
                )
                if self.verbose:
                    _print(
                        f"Attaching {probe.bpf_fn} to {probe.function} at "
                        f"address {address:#x}"
                    )

        self.attach_site_probes(bpf_instance)

    def attach_site_probes(self, bpf_instance):
        """
        Attach the probes at the copies of the functions. A copy that cannot
        be probed does not stop the tracer, since the other copies can still
        be traced. For example, uprobes on arm64 refuse some instructions
        (e.g., exclusive loads and stores), which can be the first
        instruction of an inlined copy.
        """
        # Map: function name -> addresses of the copies that are not probed
        failed = {}
        failed_entries = []

        for fn_name, address in self.site_probes:
            try:
                bpf_instance.attach_uprobe(
                    name=self.path, addr=address, fn_name=fn_name
                )
            except Exception as error:
                # BCC raises a plain Exception if a probe cannot be attached
                if self.verbose:
                    _print(
                        f"Unable to attach {fn_name} at address {address:#x}: {error}"
                    )

                # The probe that stores parameters for the copies at the
                # entry of the containing function (DW_OP_entry_value)
                if fn_name.startswith("entry_value_"):
                    failed_entries.append(address)
                else:
                    function = self.site_functions.get(address, fn_name)
                    failed.setdefault(function, []).append(address)
                continue

            if self.verbose:
                _print(f"Attaching {fn_name} at address {address:#x}")

        for function, addresses in failed.items():
            count = len(addresses)
            _print(
                f"===> Warning: {function}: {count} "
                f"{_plural(count, 'copy', 'copies')} could not be probed, "
                "calls of these copies are not traced"
            )

        for address in failed_entries:
            _print(
                f"===> Warning: unable to probe the function entry at {address:#x}, "
                "parameters read from there are shown as unknown"
            )
