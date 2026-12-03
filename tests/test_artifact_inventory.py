from pathlib import Path
import os
import struct
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import artifact_inventory as inv


def macho(payload: bytes, *, header_flags=0, section_flags=0, offset=None) -> bytes:
    segment_size = 72 + 80
    file_offset = 32 + segment_size if offset is None else offset
    header = struct.pack("<8I", 0xFEEDFACF, 0x0100000C, 0, 1, 1, segment_size, header_flags, 0)
    segment = struct.pack("<II16sQQQQiiII", 0x19, segment_size, b"__TEXT", 0, len(payload),
                          file_offset, len(payload), 7, 7, 1, 0)
    section = struct.pack("<16s16sQQ8I", b"__text", b"__TEXT", 0, len(payload),
                          file_offset, 0, 0, 0, section_flags, 0, 0, 0)
    return header + segment + section + payload


class ArtifactInventoryTests(unittest.TestCase):
    def roots(self, base):
        target = base / "target"
        build = base / "build"
        target.mkdir()
        build.mkdir()
        return target, build

    def test_union_exact_duplicates_and_protected_incremental_alias(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            target, build = self.roots(root)
            session = build / "debug/incremental/crate/s-abc-def-ghi"
            session.mkdir(parents=True)
            work = session / "a.o"
            work.write_bytes(b"identical")
            os.link(work, target / "alias.o")
            (build / "other.o").write_bytes(b"identical")
            (build / "different.o").write_bytes(b"different")
            (target / "zero").write_bytes(b"")
            (target / "external-link").symlink_to(root / "not-read")
            report = inv.run_inventory(target, build, [], 10_000, 0)
            self.assertEqual(report["union"]["unique_inodes"], 4)
            self.assertEqual(report["union"]["logical_bytes"], 27)
            self.assertEqual(report["roots"]["target"]["logical_bytes"], 9)
            self.assertEqual(report["roots"]["build"]["logical_bytes"], 27)
            self.assertEqual(report["existing_hardlink_alias_paths"], 1)
            self.assertEqual(report["existing_shared_logical_alias_bytes"], 9)
            self.assertEqual(report["whole_file_duplicates"]["observed_payload_redundancy_bytes"], 9)
            group = report["whole_file_duplicates"]["largest_groups"][0]
            self.assertIn("incremental-session-or-lock", group["protections"])
            self.assertIn("references-not-proven-complete", group["protections"])
            self.assertEqual(report["reachable_kind_totals_nonadditive"]["incremental"]["logical_bytes"], 9)
            self.assertEqual(report["skipped_nonregular_paths"]["symlinks"], 1)
            self.assertFalse(report["debug_maps"]["coverage_complete"])

    def test_stock_fingerprint_and_session_shapes_are_protected(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            target, build = self.roots(root)
            cache = build / "debug/incremental/crate"
            for name in ("s-abc-def-ghi", "s-abc-def-working"):
                session = cache / name
                session.mkdir(parents=True)
                (session / "dep-graph.bin").write_bytes(b"graph")
            (cache / "s-abc-def.lock").write_bytes(b"")
            fingerprint = build / "debug/build/crate/hash/fingerprint"
            fingerprint.mkdir(parents=True)
            (fingerprint / "dep-lib").write_bytes(b"cargo")
            report = inv.run_inventory(target, build, [], 100, 0)
            observations = report["incremental_session_observations"]
            self.assertEqual(observations["observed_nonempty_finalized_sessions"], 1)
            self.assertEqual(observations["observed_nonempty_working_sessions"], 1)
            self.assertEqual(observations["sibling_lock_file_paths"], 1)
            self.assertEqual(observations["finalized_sessions_missing_observed_matching_lock"], 0)
            self.assertEqual(report["reachable_kind_totals_nonadditive"]["cargo-state"]["logical_bytes"], 5)

    def test_debug_map_protects_exact_inode_and_archive_carrier(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            target, build = self.roots(root)
            obj = build / "a'b.o"
            obj.write_bytes(b"obj")
            alias = target / "other.o"
            os.link(obj, alias)
            archive = build / "libfoo.rlib"
            archive.write_bytes(b"archive")
            roots, _, paths, skipped = inv.inventory(target, build)
            escape = str(obj).replace("'", "''")
            text = (
                "objects:\n"
                f"  - filename: '{escape}'\n"
                f"  - filename: '{archive}(member.o)'\n"
                f"  - filename: {build / 'missing.o'}\n"
                "  - filename: relative.o\n"
                "  - filename: '/outside/a.o'\n"
                "  - filename: [bad]\n"
            )
            result = inv.apply_debug_map(text, roots, paths)
            self.assertEqual(result["matched_object_refs"], 1)
            self.assertEqual(result["matched_archive_member_refs"], 1)
            self.assertEqual(result["missing_inside_roots"], 1)
            self.assertEqual(result["unresolved_relative"], 1)
            self.assertEqual(result["outside_roots"], 1)
            self.assertEqual(result["malformed_entries"], 1)
            self.assertIn("debug-map-object", paths[alias.resolve()].protections)
            self.assertIn("debug-map-archive-carrier", paths[archive.resolve()].protections)
            inv.verify_unchanged(roots, paths, skipped)

    def test_macho_file_backed_sections_bounded_and_nonadditive(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            target, build = self.roots(root)
            for i, payload in enumerate((b"same section", b"same section", b"diff section")):
                (build / f"o{i}.o").write_bytes(macho(payload, header_flags=i))
            (build / "zero.o").write_bytes(macho(b"zero", section_flags=1, offset=0))
            (build / "malformed.o").write_bytes(macho(b"bad", offset=9999))
            report = inv.run_inventory(target, build, [], 10_000, 10_000)
            sections = report["mach_o_sections"]
            self.assertEqual(sections["header_status"]["thin-macho64"], 4)
            self.assertEqual(sections["header_status"]["malformed-macho"], 1)
            self.assertEqual(sections["file_backed_section_bytes"], 36)
            self.assertEqual(sections["observed_equal_section_payload_bytes"], 12)
            self.assertEqual(report["whole_file_duplicates"]["observed_payload_redundancy_bytes"], 0)
            skipped = inv.run_inventory(target, build, [], 0, 0)
            self.assertEqual(skipped["mach_o_sections"]["observed_equal_section_payload_bytes"], 0)
            self.assertGreater(skipped["mach_o_sections"]["skipped_candidate_groups"], 0)
            self.assertGreater(skipped["whole_file_duplicates"]["skipped_candidate_groups"], 0)

    def test_same_root_no_double_count_and_detect_changes(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            target = root / "cache"
            target.mkdir()
            (target / "file").write_bytes(b"x")
            report = inv.run_inventory(target, target, [], 100, 0)
            self.assertEqual(report["root_layout"], "same-root")
            self.assertEqual(report["union"]["logical_bytes"], 1)
            roots, _, paths, skipped = inv.inventory(target, target)
            (target / "new").write_bytes(b"new")
            with self.assertRaisesRegex(RuntimeError, "changed while scanning"):
                inv.verify_unchanged(roots, paths, skipped)

    def test_outside_hardlink_never_recommended_for_replacement(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            target, build = self.roots(root)
            item = target / "file.o"
            item.write_bytes(b"x")
            os.link(item, root / "outside")
            report = inv.run_inventory(target, build, [], 10, 0)
            self.assertEqual(report["outside_link_inodes"], 1)

    def test_scalar_decoding_rejects_unsupported(self):
        self.assertEqual(inv.decode_yaml_scalar("'a''b'"), "a'b")
        self.assertEqual(inv.decode_yaml_scalar('"a b"'), "a b")
        for bad in ("", "'bad", "'a'b'", "[list]", "x # comment"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                inv.decode_yaml_scalar(bad)


if __name__ == "__main__":
    unittest.main()
