"""
Tests of the probes of the traced functions (adapted from pg-lock-tracer)
"""

import re
import struct
import sys
import unittest
from unittest import mock

from pg_plan_alternatives.dwarf_sites import ArgLocation, Site
from pg_plan_alternatives.pg_plan_alternatives import PROBES
from pg_plan_alternatives.probes import Probe, ProbeSites

ADD_PATH = Probe(
    "add_path",
    "bpf_add_path",
    "pathnode.c",
    (("parent_rel", "void *"), ("new_path", "void *")),
)


def site(address, kind="inlined"):
    return Site(
        "add_path",
        address,
        kind,
        (
            ("parent_rel", "void *", ArgLocation("register", register="di")),
            ("new_path", "void *", ArgLocation("unavailable")),
        ),
    )


def debug_info_with_symbols(symbols):
    """
    A debug file with the given symbols (name -> address)
    """
    names = b"\x00"
    entries = b""
    for name, address in symbols.items():
        entries += struct.pack("<IBBHQQ", len(names), 0, 0, 0, address, 0)
        names += name.encode() + b"\x00"

    debug_info = mock.Mock(little_endian=True)
    symbol_table = debug_info.get_section_by_name.return_value
    symbol_table.data.return_value = entries
    symbol_table.stringtable.data.return_value = names
    return debug_info


def printed(output):
    """
    The messages printed to stderr
    """
    messages = []
    for call in output.call_args_list:
        assert call.kwargs.get("file") is sys.stderr
        messages.append(call.args[0])
    return messages


class ProbeTests(unittest.TestCase):
    def test_probes(self):
        """
        The handlers of the probes of the tracer
        """
        self.assertListEqual(
            ["handle_set_rel_pathlist", "handle_add_path", "handle_create_plan"],
            [probe.handler for probe in PROBES],
        )


class CallSiteTests(unittest.TestCase):
    def resolve(
        self, symbols, sites, debug_info=True, part_symbols=None, verbose=False
    ):
        """
        Resolve the call sites of add_path with the given symbol addresses
        and DWARF call sites. part_symbols are the symbols of the debug
        information (e.g., of the partial copies add_path.part.N).
        """
        tracer = ProbeSites("/bin/postgres", verbose=verbose)

        resolver = mock.Mock()
        resolver.find_sites.return_value = sites

        def symbol_addresses(_path, regex):
            if re.match(regex, "add_path"):
                return [(b"add_path", address) for address in symbols]
            return []

        module = "pg_plan_alternatives.probes"
        with (
            mock.patch(
                f"{module}.find_debug_info",
                return_value=(
                    debug_info_with_symbols(part_symbols or {}) if debug_info else None
                ),
            ),
            mock.patch(f"{module}.DwarfSiteResolver", return_value=resolver),
            mock.patch(
                f"{module}.BPFHelper.user_functions_and_addresses",
                side_effect=symbol_addresses,
            ),
            mock.patch("builtins.print") as output,
        ):
            code = tracer.resolve([ADD_PATH])

        tracer.printed = printed(output)
        return tracer, code

    def test_symbol_without_debug_info(self):
        """
        Only the symbol is probed if there is no debug information
        """
        tracer, code = self.resolve([0x100], [], debug_info=False)

        self.assertEqual("", code)
        self.assertListEqual([], tracer.site_probes)
        self.assertDictEqual({"add_path": {0x100}}, tracer.symbols)
        self.assertListEqual([], tracer.printed)

    def test_symbol_and_inlined_sites(self):
        """
        The symbol is probed and the inlined copies at their call sites
        """
        tracer, code = self.resolve(
            [0x100], [site(0x100, kind="out_of_line"), site(0x200)]
        )

        # The out-of-line copy is covered by the probe on the symbol
        self.assertListEqual([("site_add_path_200", 0x200)], tracer.site_probes)
        self.assertIn("handle_add_path(ctx, parent_rel, new_path);", code)

        # Inlined copies are reported
        self.assertListEqual(
            [
                "===> add_path: probed on its symbol and at 1 inlined copy "
                "(new_path unknown at 1 copy)"
            ],
            tracer.printed,
        )

    def test_copy_without_symbol(self):
        """
        A copy without symbol (e.g., a static function of a stripped binary)
        is probed at its address, without a message (unless verbose)
        """
        out_of_line = Site(
            "add_path",
            0x300,
            "out_of_line",
            (
                ("parent_rel", "void *", ArgLocation("register", register="di")),
                ("new_path", "void *", ArgLocation("register", register="si")),
            ),
        )
        tracer, code = self.resolve([], [out_of_line])

        self.assertListEqual([("site_add_path_300", 0x300)], tracer.site_probes)
        self.assertIn("void *new_path = (void *)ctx->si;", code)
        self.assertListEqual([], tracer.printed)

        tracer, _ = self.resolve([], [out_of_line], verbose=True)
        self.assertTrue(tracer.printed[0].startswith("===> Function add_path not"))

    def test_inlined_sites_only(self):
        """
        A function without symbol is probed at its call sites only
        """
        tracer, _ = self.resolve([], [site(0x200), site(0x300)])

        # Both copies read the parameters from the same locations and share
        # one BPF program
        self.assertListEqual(
            [("site_add_path_200", 0x200), ("site_add_path_200", 0x300)],
            tracer.site_probes,
        )
        self.assertDictEqual({"add_path": set()}, tracer.symbols)

    def test_partial_copies(self):
        """
        The rest of a partially inlined function (add_path.part.0) is not
        probed, the call is reported by the inlined copy already
        """
        tracer, _ = self.resolve(
            [0x100],
            [
                site(0x200),
                site(0x300, kind="out_of_line"),
                site(0x400, kind="out_of_line"),
            ],
            part_symbols={
                "add_path.part.0": 0x300,
                "add_path.part.0.cold": 0x400,
                "xadd_path.part.0": 0x400,
            },
        )

        self.assertListEqual(
            [("site_add_path_200", 0x200), ("site_add_path_200", 0x400)],
            tracer.site_probes,
        )

    def test_partial_copies_shared_name(self):
        """
        The linker stores a name that is the end of another name only once
        """
        debug_info = debug_info_with_symbols({"xadd_path.part.0": 0x400})
        symbol_table = debug_info.get_section_by_name.return_value
        symbol_table.data.return_value += struct.pack("<IBBHQQ", 2, 0, 0, 0, 0x300, 0)

        self.assertSetEqual({0x300}, ProbeSites.partial_copies(debug_info, "add_path"))

    def test_partial_copies_without_symbols(self):
        """
        Debug information without a symbol table
        """
        debug_info = mock.Mock()
        debug_info.get_section_by_name.return_value = None
        self.assertSetEqual(set(), ProbeSites.partial_copies(debug_info, "add_path"))

    def test_no_symbol_and_no_debug_info(self):
        """
        A function without symbol and debug information cannot be traced
        """
        with self.assertRaisesRegex(ValueError, "debug symbols"):
            self.resolve([], [], debug_info=False)

        with self.assertRaisesRegex(ValueError, "or its debug information"):
            self.resolve([], [])

    def test_attach_probes(self):
        """
        The symbols and the copies are probed at their addresses
        """
        tracer, _ = self.resolve([0x100], [site(0x200)])
        bpf_instance = mock.Mock()

        with mock.patch("builtins.print"):
            tracer.attach(bpf_instance, [ADD_PATH])

        self.assertListEqual(
            [
                mock.call(name="/bin/postgres", addr=0x100, fn_name="bpf_add_path"),
                mock.call(
                    name="/bin/postgres", addr=0x200, fn_name="site_add_path_200"
                ),
            ],
            bpf_instance.attach_uprobe.call_args_list,
        )

    def test_attach_failure(self):
        """
        A copy that cannot be probed (e.g., an instruction that uprobes on
        arm64 refuse) is reported and does not stop the tracer
        """
        tracer, _ = self.resolve([], [site(0x200), site(0x300), site(0x400)])
        bpf_instance = mock.Mock()

        def attach_uprobe(name, addr, fn_name):
            if addr in (0x200, 0x400):
                raise Exception(f"Failed to attach BPF program {fn_name} to uprobe")

        bpf_instance.attach_uprobe.side_effect = attach_uprobe

        with mock.patch("builtins.print") as output:
            tracer.attach(bpf_instance, [ADD_PATH])

        self.assertEqual(3, bpf_instance.attach_uprobe.call_count)
        self.assertListEqual(
            [
                "===> Warning: add_path: 2 copies could not be probed, "
                "calls of these copies are not traced"
            ],
            printed(output),
        )

    def test_print_probe_details(self):
        """
        The verbose output describes the probes of a function
        """
        inlined = Site(
            "add_path",
            0x200,
            "inlined",
            (
                ("parent_rel", "void *", ArgLocation("register", register="r9")),
                ("new_path", "void *", ArgLocation("constant", value=7)),
            ),
            caller="add_paths_to_joinrel",
            via=("try_nestloop_path",),
        )

        with mock.patch("builtins.print") as output:
            ProbeSites.print_probe_details(ADD_PATH, {0x100}, [inlined], True)

        self.assertListEqual(
            [
                "add_path (pathnode.c):",
                "  probe on the symbol at 0x100 (parameters from the calling convention)",
                "  probe on the inlined copy in add_paths_to_joinrel "
                "(via try_nestloop_path) at 0x200: "
                "parent_rel from %r9, new_path from constant 7",
            ],
            printed(output),
        )

        with mock.patch("builtins.print") as output:
            ProbeSites.print_probe_details(ADD_PATH, {0x100}, [], False)

        self.assertEqual(
            "  other copies unknown (no debug information)", printed(output)[-1]
        )

    def test_print_call_sites(self):
        """
        The summary of the probes of a function
        """
        for symbols, sites, summary in (
            (
                {0x100},
                [site(0x200), site(0x300)],
                "===> add_path: probed on its symbol and at 2 inlined copies "
                "(new_path unknown at 2 copies)",
            ),
            (
                set(),
                [site(0x200)],
                "===> add_path: no symbol, probed at 1 inlined copy "
                "(new_path unknown at 1 copy)",
            ),
            (
                {0x100},
                [site(0x200, kind="out_of_line")],
                "===> add_path: probed on its symbol and at 1 copy "
                "(new_path unknown at 1 copy)",
            ),
        ):
            with mock.patch("builtins.print") as output:
                ProbeSites.print_call_sites(ADD_PATH, symbols, sites)
            self.assertListEqual([summary], printed(output))


if __name__ == "__main__":
    unittest.main()
