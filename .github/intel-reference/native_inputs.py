"""Verified native static Qt and Mach-O input checks reused without product edits."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import uuid

def require(condition, message):
    if not condition:
        raise RuntimeError(message)

def digest(path):
    hasher = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()

def tree_identity(root):
    """Hash relative paths, file content, and literal symlink targets."""
    root = Path(root).resolve(strict=True)
    hasher = hashlib.sha256()
    files = links = total_bytes = 0
    for directory, names, filenames in os.walk(root, followlinks=False):
        names.sort()
        for name in sorted(names + filenames):
            path = Path(directory) / name
            relative = path.relative_to(root).as_posix()
            if path.is_symlink():
                row = [relative, "symlink", os.readlink(path)]
                links += 1
            elif path.is_file():
                row = [relative, "file", digest(path)]
                files += 1
                total_bytes += path.stat().st_size
            else:
                continue
            hasher.update(json.dumps(row, separators=(",", ":")).encode() + b"\n")
    require(files > 100, "Input tree unexpectedly small")
    return {"sha256": hasher.hexdigest(), "files": files, "symlinks": links,
            "bytes": total_bytes, "method": "sorted relative path, SHA256 file content, literal symlink target; v1"}

def command(*args):
    return subprocess.check_output(args, text=True).strip()

def write(path, data):
    Path(path).write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")

def macho_identity(path):
    data = Path(path).read_bytes()
    require(data[:4] == b"\xcf\xfa\xed\xfe", "Expected a thin 64-bit Mach-O executable")
    header = struct.unpack_from("<IiiIIIII", data)
    require(header[1] == 0x01000007 and header[3] == 2, "Expected an Intel MH_EXECUTE executable")
    result = {"executable_sha256": hashlib.sha256(data).hexdigest()}
    offset, section_count, symtab, text_index = 32, 0, None, None
    for _ in range(header[4]):
        command, size = struct.unpack_from("<II", data, offset)
        require(size >= 8 and offset + size <= 32 + header[5], "Malformed Mach-O load command")
        if command == 0x1b:
            result["uuid"] = str(uuid.UUID(bytes=data[offset + 8:offset + 24]))
        elif command == 0x2:
            symtab = struct.unpack_from("<IIII", data, offset + 8)
        elif command == 0x19:
            sections = struct.unpack_from("<I", data, offset + 64)[0]
            for index in range(sections):
                section_count += 1
                section = offset + 72 + 80 * index
                require(section + 80 <= offset + size, "Mach-O section exceeds command")
                if (data[section + 16:section + 32].rstrip(b"\0"), data[section:section + 16].rstrip(b"\0")) == (b"__TEXT", b"__text"):
                    address, length, file_offset = struct.unpack_from("<QQI", data, section + 32)
                    require(file_offset + length <= len(data), "Text section exceeds executable")
                    result.update(text_section_address=address, text_section_bytes=length,
                        text_section_sha256=hashlib.sha256(data[file_offset:file_offset + length]).hexdigest())
                    text_index = section_count
        offset += size
    require("uuid" in result and text_index is not None and symtab is not None, "Missing UUID, code, or SYMTAB")
    symoff, nsyms, stroff, strsize = symtab
    require(symoff + nsyms * 16 <= len(data) and stroff + strsize <= len(data), "Symbol table exceeds executable")
    named = 0
    examples = []
    for index in range(nsyms):
        strx, kind, section, _, value = struct.unpack_from("<IBBHQ", data, symoff + index * 16)
        if not kind & 0xe0 and kind & 0x0e == 0x0e and section == text_index and 0 < strx < strsize:
            named += 1
            stop = data.find(b"\0", stroff + strx, stroff + strsize)
            require(stop >= 0, "Unterminated Mach-O symbol name")
            name = data[stroff + strx:stop].decode("utf-8", errors="replace")
            if len(examples) < 6 and any(part in name for part in ("ProcessQueue", "ValidationSignals", "serviceQueue")):
                examples.append(name[:240])
    result.update(symbol_count=nsyms, named_text_symbols=named, symbol_examples=examples)
    return result

def same_code(left, right):
    return all(left[key] == right[key] for key in ("uuid", "text_section_sha256", "text_section_address", "text_section_bytes"))

def preserve_gui_symbols(work, label, source, deployed, packaged):
    original, stripped = macho_identity(source), macho_identity(deployed)
    require(same_code(original, stripped), "Deploy stripping changed GUI UUID or executable code")
    require(original["named_text_symbols"] > 1000, "Unstripped GUI lacks function symbol metadata")
    shutil.copy2(source, packaged)
    copied = macho_identity(packaged)
    require(copied == original, "Copied GUI differs from its actual unstripped build output")
    write(work / ("gui-symbols-" + label + ".json"), {"status": "copied-before-signing", "unstripped": original,
          "deploy_copy": stripped, "compiler_flags_changed": False, "scope": "Only function metadata is preserved; UUID and text code are unchanged."})

def verify_packaged_gui(work, label, packaged):
    path = work / ("gui-symbols-" + label + ".json")
    receipt = json.loads(path.read_text())
    identity = macho_identity(packaged)
    original = receipt["unstripped"]
    require(same_code(identity, original) and identity["named_text_symbols"] == original["named_text_symbols"],
            "Signing changed GUI code identity or removed function symbols")
    receipt.update(status="passed", signed_package=identity)
    write(path, receipt)

def static_archive_identity(path):
    """Inspect every non-index ar member without relying on a library suffix."""
    path = Path(path)
    total_size = path.stat().st_size
    objects = indexes = 0
    with path.open("rb") as stream:
        require(stream.read(8) == b"!<arch>\n", "Expected an ar static archive: " + str(path))
        while stream.tell() < total_size:
            header = stream.read(60)
            require(len(header) == 60 and header[-2:] == b"`\n", "Malformed archive member header")
            name = header[:16].decode("ascii").strip()
            size = int(header[48:58])
            start = stream.tell()
            end = start + size
            require(end <= total_size, "Archive member exceeds file size")
            if name.startswith("#1/"):
                length = int(name[3:])
                require(0 < length <= size and length <= 4096, "Invalid BSD archive member name")
                name = stream.read(length).decode("utf-8", errors="strict").rstrip("\0")
            if name in ("/", "//", "/SYM64/", "__.SYMDEF", "__.SYMDEF SORTED", "__.SYMDEF_64", "__.SYMDEF_64 SORTED"):
                indexes += 1
            else:
                payload = stream.read(16)
                endian = {b"\xcf\xfa\xed\xfe": "<", b"\xfe\xed\xfa\xcf": ">"}.get(payload[:4])
                require(endian is not None and len(payload) == 16, "Archive member is not a 64-bit Mach-O object: " + name)
                _, cpu_type, _, file_type = struct.unpack(endian + "IiiI", payload)
                require(cpu_type == 0x01000007, "Archive contains a non-x86_64 member: " + name)
                require(file_type == 1, "Archive contains non-MH_OBJECT code: " + name)
                objects += 1
            stream.seek(end + (size % 2))
        require(stream.tell() == total_size, "Unexpected archive trailing data")
    require(objects > 0, "Archive contains no Mach-O objects")
    return {"sha256": digest(path), "bytes": total_size, "object_members": objects,
            "index_members": indexes, "architecture": "x86_64", "file_type": "MH_OBJECT", "container": "ar"}

def qt_module_identity(prefix, name):
    root = prefix.resolve(strict=True)
    module = "Qt6" + name
    directory = prefix / "lib/cmake" / module
    targets = directory / (module + "Targets.cmake")
    release = directory / (module + "Targets-release.cmake")
    require(targets.is_file() and release.is_file(), "Qt imported target metadata missing: " + name)
    require(re.search(r"add_library\(Qt6::" + name + r"\s+STATIC\s+IMPORTED\)", targets.read_text()),
            "Qt target is not STATIC IMPORTED: " + name)
    matches = re.findall(r'IMPORTED_LOCATION_RELEASE\s+"([^"\n]+)"', release.read_text())
    require(len(matches) == 1, "Expected one release archive location: " + name)
    location = matches[0].replace("${_IMPORT_PREFIX}", str(prefix))
    require("$" not in location, "Unresolved Qt archive location")
    archive = Path(location).resolve(strict=True)
    require(archive.is_relative_to(root), "Qt imported location escapes the shared dependency prefix")
    allowed = [prefix / "lib" / ("libQt6" + name + ".a"),
               prefix / "lib" / ("Qt" + name + ".framework") / "Versions/A" / ("Qt" + name),
               prefix / "lib" / ("Qt" + name + ".framework") / ("Qt" + name)]
    require(any(path.exists() and path.resolve() == archive for path in allowed), "Unexpected Qt static installation layout")
    return {"path": str(archive.relative_to(root)), "imported_type": "STATIC",
            "framework": bool(re.search(r"FRAMEWORK\s+(?:1|TRUE|ON)", targets.read_text())),
            **static_archive_identity(archive)}

def qt_inventory(work, prefix):
    report = {"prefix": str(prefix), "prefix_exists": prefix.is_dir(), "modules": {},
              "toolchain_exists": (prefix / "toolchain.cmake").is_file()}
    for name in ("Core", "Gui", "Widgets"):
        try:
            report["modules"][name] = {"status": "passed", **qt_module_identity(prefix, name)}
        except (OSError, ValueError, RuntimeError) as exc:
            report["modules"][name] = {"status": "failed", "error": str(exc)}
    version_files = list((prefix / "lib/cmake/Qt6Core").glob("*ConfigVersion*.cmake"))
    report["qt_6_8_3_metadata"] = any("6.8.3" in path.read_text() for path in version_files)
    report["installed_lib_entries"] = sorted(path.name for path in (prefix / "lib").glob("Qt*.framework"))[:16]
    toolchain = prefix / "toolchain.cmake"
    if toolchain.is_file():
        report["toolchain_sha256"] = digest(toolchain)
        report["toolchain_compiler_lines"] = [line.strip() for line in toolchain.read_text().splitlines()
            if line.strip().startswith(("set(CMAKE_C_COMPILER ", "set(CMAKE_CXX_COMPILER ", "set(CMAKE_AR "))][:6]
    write(work / "qt-inventory.json", report)
    print("INTEL_NATIVE_QT_INVENTORY_JSON=" + json.dumps(report, separators=(",", ":")), flush=True)
    require(all(module["status"] == "passed" for module in report["modules"].values()), "Static Qt archive inspection failed; see inventory")
    require(report["qt_6_8_3_metadata"], "Expected Qt 6.8.3")
    return report
