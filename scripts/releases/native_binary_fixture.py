"""Non-executable native header/signature fixtures for Linux release-policy tests."""
import hashlib
import struct


def macho(target):
    # One small page, a macOS 12 build command and an embedded SHA-256 ad hoc signature.
    payload = struct.pack('<8I', 0xfeedfacf, 0x100000c if target.startswith('aarch64') else 0x1000007,
                          0, 2, 2, 40, 0, 0)
    payload += struct.pack('<6I', 0x32, 24, 1, 12 << 16, 12 << 16, 0)
    payload += struct.pack('<4I', 0x1d, 16, 72, 20 + 44 + 32)
    directory = struct.pack('>9I4BI', 0xfade0c02, 76, 0x20001, 2, 44, 40, 0, 1, len(payload), 32, 2, 0, 12, 0)
    directory += hashlib.sha256(payload).digest()
    return payload + struct.pack('>5I', 0xfade0cc0, 20 + len(directory), 1, 0, 20) + directory


def pe(import_name='KERNEL32.dll'):
    data = bytearray(1024)
    data[:2] = b'MZ'
    struct.pack_into('<I', data, 60, 64)
    data[64:68] = b'PE\0\0'
    struct.pack_into('<HH', data, 68, 0x8664, 1)
    struct.pack_into('<HH', data, 84, 240, 2)
    struct.pack_into('<H', data, 88, 0x20b)
    struct.pack_into('<H', data, 88 + 68, 3)
    struct.pack_into('<II', data, 88 + 120, 0x1000, 40)
    struct.pack_into('<IIII', data, 328 + 8, 512, 0x1000, 512, 512)
    struct.pack_into('<5I', data, 512, 1, 0, 0, 0x1040, 1)
    name = import_name.encode('ascii') + b'\0'
    if len(name) > 256:
        raise ValueError('Fixture import name is too long')
    data[576:576 + len(name)] = name
    return bytes(data)
