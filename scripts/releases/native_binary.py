"""Read-only native executable checks, runnable on the Linux release publisher."""
import hashlib
import struct

# Windows OS libraries only; separately installed Visual C++ runtime DLLs stay excluded.
# combase supplies the OS COM/WinRT runtime on the supported Windows versions.
SYSTEM_DLLS = set(('advapi32 bcrypt bcryptprimitives cfgmgr32 combase crypt32 cryptbase dbghelp dnsapi gdi32 iphlpapi '
                   'kernel32 kernelbase mswsock ncrypt netapi32 ntdll normaliz ole32 oleaut32 powrprof '
                   'psapi rpcrt4 secur32 setupapi shell32 shlwapi sspicli user32 userenv ucrtbase version '
                   'winhttp winmm wintrust wldap32 ws2_32 wtsapi32').split())


def verify_macho(data, target):
    if len(data) < 32 or data[:4] != b'\xcf\xfa\xed\xfe':
        raise ValueError('Expected a thin 64-bit Mach-O executable')
    cpu, _, kind, count, size = struct.unpack_from('<IIIII', data, 4)
    expected = 0x100000c if target.startswith('aarch64') else 0x1000007
    if cpu != expected or kind != 2 or size > len(data) - 32:
        raise ValueError('Mach-O executable architecture/header mismatch')
    cursor, signature, minimum = 32, None, None
    for _ in range(count):
        if cursor + 8 > 32 + size:
            raise ValueError('Truncated Mach-O commands')
        command, length = struct.unpack_from('<II', data, cursor)
        if length < 8 or cursor + length > 32 + size:
            raise ValueError('Invalid Mach-O load command')
        if command in (0xc, 0x80000018, 0x8000001f, 0x80000023):
            offset = struct.unpack_from('<I', data, cursor + 8)[0]
            if not 24 <= offset < length:
                raise ValueError('Invalid Mach-O library reference')
            name = data[cursor + offset:cursor + length].split(b'\0', 1)[0]
            if not name.startswith((b'/usr/lib/', b'/System/Library/')):
                raise ValueError('Mach-O requires a non-system library')
        if command == 0x32 and length >= 24:
            platform, minimum = struct.unpack_from('<II', data, cursor + 8)
            if platform != 1:
                raise ValueError('Expected macOS executable')
        elif command == 0x24 and length >= 16:
            minimum = struct.unpack_from('<I', data, cursor + 8)[0]
        if command == 0x1d and length == 16:
            signature = struct.unpack_from('<II', data, cursor + 8)
        cursor += length
    if cursor != 32 + size or minimum is None or minimum > (12 << 16) or signature is None:
        raise ValueError('Missing macOS baseline or ad hoc signature')
    offset, size = signature
    if offset + size > len(data) or size < 12:
        raise ValueError('Invalid Mach-O signature bounds')
    blob = data[offset:offset + size]
    magic, length, count = struct.unpack_from('>III', blob)
    if magic != 0xfade0cc0 or length > len(blob) or 12 + count * 8 > length:
        raise ValueError('Invalid embedded Mach-O signature')
    directories = []
    for index in range(count):
        slot, start = struct.unpack_from('>II', blob, 12 + index * 8)
        if slot == 0:
            directories.append(start)
    if len(directories) != 1:
        raise ValueError('Missing Mach-O CodeDirectory')
    start = directories[0]
    if start + 44 > length:
        raise ValueError('Truncated Mach-O CodeDirectory')
    magic, cdsize, _, flags, hashes, _, _, pages, limit = struct.unpack_from('>9I', blob, start)
    hash_size, hash_type, _, page_shift = struct.unpack_from('4B', blob, start + 36)
    if (magic != 0xfade0c02 or not flags & 2 or start + cdsize > length or cdsize < 44
            or hash_type != 2 or hash_size != 32 or not 1 <= page_shift <= 20
            or hashes < 44 or hashes + pages * hash_size > cdsize or limit != offset):
        raise ValueError('Expected a SHA-256 ad hoc Mach-O signature')
    page_size = 1 << page_shift
    if pages != (limit + page_size - 1) // page_size:
        raise ValueError('Invalid Mach-O signature page count')
    for page in range(pages):
        actual = hashlib.sha256(data[page * page_size:min((page + 1) * page_size, limit)]).digest()
        if actual != blob[start + hashes + page * 32:start + hashes + (page + 1) * 32]:
            raise ValueError('Mach-O signature page hash mismatch')


def verify_pe(data):
    if len(data) < 64 or data[:2] != b'MZ':
        raise ValueError('Expected a Windows PE executable')
    pe = struct.unpack_from('<I', data, 60)[0]
    if pe + 264 > len(data) or data[pe:pe + 4] != b'PE\0\0':
        raise ValueError('Invalid Windows PE header')
    machine, sections = struct.unpack_from('<HH', data, pe + 4)
    optional_size, flags = struct.unpack_from('<HH', data, pe + 20)
    optional = pe + 24
    if machine != 0x8664 or not flags & 2 or flags & 0x2000 or optional_size < 240 or struct.unpack_from('<H', data, optional)[0] != 0x20b:
        raise ValueError('Expected an x64 PE32+ executable, not a DLL')
    if struct.unpack_from('<H', data, optional + 68)[0] != 3:
        raise ValueError('Expected Windows console subsystem')
    table = optional + optional_size
    if table + sections * 40 > len(data):
        raise ValueError('Truncated PE section table')

    for index in range(sections):
        raw_size, raw = struct.unpack_from('<II', data, table + index * 40 + 16)
        if raw + raw_size > len(data):
            raise ValueError('Truncated PE section contents')

    def file_offset(rva, size):
        for index in range(sections):
            virtual_size, address, raw_size, raw = struct.unpack_from('<IIII', data, table + index * 40 + 8)
            if address <= rva and rva + size <= address + raw_size and raw + rva - address + size <= len(data):
                return raw + rva - address
        raise ValueError('PE address is outside file-backed sections')

    # Refuse delayed imports rather than silently bypassing the DLL policy.
    if struct.unpack_from('<II', data, optional + 112 + 13 * 8) != (0, 0):
        raise ValueError('Unexpected delayed PE imports')
    rva, size = struct.unpack_from('<II', data, optional + 120)
    if not rva or size < 20:
        raise ValueError('Missing Windows system imports')
    cursor = file_offset(rva, size)
    for position in range(cursor, cursor + size - 19, 20):
        entry = struct.unpack_from('<5I', data, position)
        if not any(entry):
            return
        name_offset = file_offset(entry[3], 1)
        raw = data[name_offset:name_offset + 256].split(b'\0', 1)
        if len(raw) != 2:
            raise ValueError('Unterminated PE import')
        name = raw[0].decode('ascii').lower()
        if not name.endswith('.dll') or (name[:-4] not in SYSTEM_DLLS and not name.startswith(('api-ms-win-', 'ext-ms-win-'))):
            raise ValueError(f'Windows executable requires an unbundled runtime: {name}')
    raise ValueError('Unterminated PE import table')


def check_native(path, target):
    try:
        data = path.read_bytes()
        if 'apple' in target:
            verify_macho(data, target)
        else:
            verify_pe(data)
    except (struct.error, UnicodeError, IndexError) as error:
        raise ValueError(f'Malformed native executable: {path.name}') from error
