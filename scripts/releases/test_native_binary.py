"""Reject swapped CPUs, unsigned/tampered payloads and unbundled runtimes."""
import struct
import unittest
from layout import DESKTOP_TARGETS, groups
from native_binary import verify_macho, verify_pe
from native_binary_fixture import macho, pe


class NativeBinaryTests(unittest.TestCase):
    def test_desktop_targets_only_ship_hosts(self):
        for target in DESKTOP_TARGETS:
            self.assertEqual([(track, component) for track, component, _ in groups(target)], [('suite', 'host')])

    def test_macho_cpu_signature_integrity_and_minimum_os(self):
        arm = 'aarch64-apple-darwin'
        for target in ('aarch64-apple-darwin', 'x86_64-apple-darwin'):
            verify_macho(macho(target), target)
        with self.assertRaisesRegex(ValueError, 'architecture'):
            verify_macho(macho(arm), 'x86_64-apple-darwin')
        changed = bytearray(macho(arm))
        changed[28] ^= 1
        with self.assertRaisesRegex(ValueError, 'page hash'):
            verify_macho(changed, arm)
        struct.pack_into('<I', changed, 44, 13 << 16)
        with self.assertRaisesRegex(ValueError, 'baseline'):
            verify_macho(changed, arm)
        with self.assertRaises(ValueError):
            verify_macho(macho(arm)[:-1], arm)

    def test_pe_architecture_dll_and_runtime_dependency(self):
        verify_pe(pe())
        wrong_cpu = bytearray(pe())
        struct.pack_into('<H', wrong_cpu, 68, 0xaa64)
        with self.assertRaisesRegex(ValueError, 'x64'):
            verify_pe(wrong_cpu)
        dll = bytearray(pe())
        struct.pack_into('<H', dll, 86, 0x2002)
        with self.assertRaisesRegex(ValueError, 'not a DLL'):
            verify_pe(dll)
        runtime = pe().replace(b'KERNEL32.dll', b'VCRUNTIM.dll')
        with self.assertRaisesRegex(ValueError, 'unbundled runtime'):
            verify_pe(runtime)
        with self.assertRaises(ValueError):
            verify_pe(pe()[:600])

    def test_pe_accepts_windows_com_runtime_but_rejects_redistributable_dlls(self):
        for name in ('combase.dll', 'COMBASE.dll'):
            with self.subTest(system_import=name):
                verify_pe(pe(name))
        for name in ('VCRUNTIME140.dll', 'MSVCP140.dll', 'application-helper.dll'):
            with self.subTest(unbundled_import=name):
                with self.assertRaisesRegex(ValueError, 'unbundled runtime'):
                    verify_pe(pe(name))
