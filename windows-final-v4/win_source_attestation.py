"""Bounded PE source/version attestation for optimized Windows x86-64 images."""
import hashlib
import re
import struct


class SourceIdentityError(ValueError):
    pass


def require(value, message):
    if not value: raise SourceIdentityError(message)


def mapped_sections(data):
    require(len(data) >= 64 and data[:2] == b"MZ", "Missing DOS header")
    pe = struct.unpack_from("<I", data, 60)[0]
    require(64 <= pe <= len(data) - 24 and data[pe:pe + 4] == b"PE\0\0", "Missing bounded PE header")
    machine, count = struct.unpack_from("<HH", data, pe + 4)
    optional_size = struct.unpack_from("<H", data, pe + 20)[0]
    table = pe + 24 + optional_size
    require(machine == 0x8664 and 1 <= count <= 96, "Expected Windows x86-64 PE")
    require(optional_size >= 112 and table <= len(data) - count * 40, "Invalid optional/section headers")
    require(struct.unpack_from("<H", data, pe + 24)[0] == 0x20b, "Expected PE32+ optional header")
    result = []
    for index in range(count):
        offset = table + index * 40
        name = data[offset:offset + 8].rstrip(b"\0")
        size, raw = struct.unpack_from("<II", data, offset + 16)
        flags = struct.unpack_from("<I", data, offset + 36)[0]
        require(raw <= len(data) and size <= len(data) - raw, "PE raw section exceeds file bounds")
        if size:
            require(raw >= table + count * 40, "PE raw section overlaps headers")
            result.append((name, raw, raw + size, flags))
    return result


def source_pattern(expected_version):
    require(re.fullmatch(r"v31\.1\.2-[0-9a-f]{12}", expected_version) is not None, "Unexpected version/source format")
    value = expected_version.encode("ascii")
    source = value[8:]
    prefix = (b"\x48\xba" + value[:8] + b"\xc7\x40\x10" + source[8:12] +
              b"\x48\xb9" + source[:8] + b"\x48\x89\x10\x48\x89\x48\x08\x48\x8d\x0d")
    require(len(prefix) == 37, "Invalid fixed construction prefix")
    return prefix, b"\xc6\x40\x14\x00"


def attest_image(path, expected_version, expected_sha256):
    require(re.fullmatch(r"[0-9a-f]{64}", expected_sha256) is not None, "Invalid expected image SHA-256")
    prefix, suffix = source_pattern(expected_version)
    data = path.read_bytes()
    observed = hashlib.sha256(data).hexdigest()
    require(observed == expected_sha256, "Image SHA-256 differs from immutable manifest")
    sections = mapped_sections(data)
    literal = expected_version.encode("ascii")
    for name, start, end, flags in sections:
        if name not in (b".text", b".rdata") or not flags & 0x40000000 or flags & 0x80000000:
            continue
        offset = data.find(literal, start, end)
        if offset >= 0:
            return dict(method="contiguous-version-literal", value=expected_version, image_sha256=observed,
                        section=name.decode("ascii"), file_offset=offset, bytes=len(literal),
                        matched_sha256=hashlib.sha256(data[offset:offset + len(literal)]).hexdigest())
    matches = []
    for name, start, end, flags in sections:
        if name != b".text" or flags & 0x60000000 != 0x60000000 or flags & 0x80000000:
            continue
        offset = data.find(prefix, start, end)
        while offset >= 0:
            if offset + 45 <= end and data[offset + 41:offset + 45] == suffix:
                matches.append(offset)
            offset = data.find(prefix, offset + 1, end)
    require(len(matches) == 1, "Expected exactly one bounded45-byte version construction or a mapped contiguous version")
    offset = matches[0]
    actual = data[offset:offset + 45]
    return dict(method="x86_64-exact-version-construction", value=expected_version, image_sha256=observed,
                section=".text", file_offset=offset, bytes=45, instruction_hex=actual.hex(),
                matched_sha256=hashlib.sha256(actual).hexdigest(), wildcard_scope="Only the4-byte RIP displacement operand")
