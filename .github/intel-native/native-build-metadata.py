#!/usr/bin/env python3
"""Verify native build inputs and create paired-measurement identities."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import platform
import re
import shlex
import shutil
import struct
import subprocess
import sys
import uuid

HERE = Path(__file__).resolve().parent
EXPECTED_PATHS = {"src/scheduler.cpp", "src/test/scheduler_tests.cpp"}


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


def source_pins():
    pins = json.loads((HERE / "source-pins.json").read_text())
    for label in ("A", "B"):
        for field in ("source", "tree"):
            require(re.fullmatch(r"[0-9a-f]{40}", pins[label][field]), "Source pins are incomplete")
    require(pins["A"] == {"source": "12ed17dbb76b3d260aa24a1323ad43c91628eeb6", "tree": "a1c24722ca83e284a2215d7b660987aa210f5314"},
            "Baseline differs from current En.12")
    return pins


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


def test_presence(work, label, binary):
    finished = subprocess.run([str(binary), "--list_content"], text=True, capture_output=True)
    require(finished.returncode == 0, "Test discovery failed")
    content = finished.stdout + finished.stderr
    required = ["validationinterface_tests", "scheduler_tests"]
    if label == "B":
        required.append("serial_callbacks_yield_to_ready_scheduler_tasks")
    for name in required:
        require(len(re.findall(r"^\s*" + re.escape(name) + r"\*\s*$", content, re.MULTILINE)) == 1,
                "Required enabled test is absent or ambiguous: " + name)
    (work / ("test-list-" + label + ".txt")).write_text(content)
    write(work / ("test-presence-" + label + ".json"), {"status": "passed", "required_enabled_names": required,
          "list_exit_code": finished.returncode, "list_sha256": hashlib.sha256(content.encode()).hexdigest()})


def unit_gates(work):
    required = {"tests-A-validationinterface", "tests-A-scheduler", "tests-B-validationinterface", "tests-B-scheduler", "tests-B-yield"}
    stages = [json.loads(line) for line in (work / "stages.jsonl").read_text().splitlines()]
    units = [row for row in stages if row["stage"] in required]
    require(len(units) == len(required) and {row["stage"] for row in units} == required,
            "Required per-unit exit receipts are missing or duplicated")
    require(all(row["exit_code"] == 0 for row in units), "A required unit invocation failed")
    for label in ("A", "B"):
        require(json.loads((work / ("test-presence-" + label + ".json")).read_text())["status"] == "passed", "Test discovery did not pass")
    write(work / "unit-gates.json", {"status": "passed", "required_invocations": units})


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


def host_receipt(work):
    require(platform.system() == "Darwin" and platform.machine() == "x86_64", "Native Intel macOS host required")
    report = {"platform": platform.platform(), "uname_arch": command("/usr/bin/uname", "-m"),
              "sw_vers": command("/usr/bin/sw_vers"), "xcode": command("/usr/bin/xcodebuild", "-version"),
              "sysctl": {}, "runner_image": os.environ.get("ImageVersion"),
              "run_id": os.environ.get("GITHUB_RUN_ID"), "free_disk_bytes": shutil.disk_usage(work).free}
    for key in ("hw.model", "machdep.cpu.brand_string", "hw.logicalcpu", "hw.physicalcpu", "hw.memsize", "sysctl.proc_translated"):
        probe = subprocess.run(["/usr/sbin/sysctl", "-n", key], text=True, capture_output=True)
        report["sysctl"][key] = {"returncode": probe.returncode, "value": probe.stdout.strip(),
                                 "error": probe.stderr.strip()[:160] if probe.returncode else None}
    require(report["sysctl"]["sysctl.proc_translated"]["value"] != "1", "Translated execution is not allowed")
    write(work / "host-receipt.json", report)
    write(work / "acceptance-criteria.json", {
        "declared_before_timing": True, "require_all_unit_tests_and_correctness_cases_pass": True,
        "gui_median_reduction_min_percent": 5, "gui_faster_pairs_min": 3, "gui_total_pairs": 4,
        "cli_median_regression_max_percent": 5, "otherwise": "inconclusive; do not merge based on this measurement",
        "mainnet_hour_projection_permitted": False})
    print("INTEL_NATIVE_HOST_JSON=" + json.dumps(report, separators=(",", ":")), flush=True)


def scope(work, timing):
    expected = source_pins()
    roots = [work / "sources" / label for label in ("A", "B")]
    files = [set(command("git", "-C", str(root), "ls-files").splitlines()) for root in roots]
    require(files[0] == files[1], "Source path list changed")
    changed = []
    for relative in sorted(files[0]):
        before, after = [(root / relative).read_bytes() for root in roots]
        if before == after:
            continue
        require(relative in EXPECTED_PATHS, "Unreviewed source path: " + relative)
        changed.append(relative)
    require(set(changed) == EXPECTED_PATHS, "Reviewed batch/test scope differs")
    require((roots[0] / "src/validation.cpp").read_bytes() == (roots[1] / "src/validation.cpp").read_bytes(),
            "Intel backlog behavior changed")
    pins = json.loads((timing / "pins.template.json").read_text())
    for label in ("A", "B"):
        require(all(pins["variants"][label][key] == expected[label][key] for key in ("source", "tree")), "Timing source pins differ")
    for key in ("receipt", "patch"):
        require(digest(timing / pins["source_scope"][key]) == pins["source_scope"][key + "_sha256"],
                "Reviewed scope evidence hash changed")
    spec = importlib.util.spec_from_file_location("batch_timing_scope", timing / "native-intel-paired.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    receipt = module.validate_source_scope(timing / "pins.template.json", pins["source_scope"])
    file_hashes = receipt["files"]
    for relative in changed:
        identity = file_hashes[relative]
        if isinstance(identity, dict):
            require(digest(roots[0] / relative) == identity["baseline_sha256"], "Baseline file differs from reviewed preimage")
            identity = identity["candidate_sha256"]
        require(digest(roots[1] / relative) == identity, "Candidate file differs from reviewed image")
    write(work / "source-scope.json", {"status": "passed", "paths": changed,
                                     "product": "Intel callback cap 8 to 16; deadline and watermark unchanged", "candidate": expected["B"]})


def inputs(work, sdk, prefix, cc, cxx):
    inventory = qt_inventory(work, prefix)
    sdk_identity = tree_identity(sdk)
    dependency_identity = tree_identity(prefix)
    profile = {
        "compiler": {"version": command(str(cc), "--version"), "c_sha256": digest(cc),
                     "cxx_sha256": digest(cxx), "cmake": command("cmake", "--version"),
                     "ninja": command("ninja", "--version")},
        "sdk_sha256": sdk_identity["sha256"],
        "dependencies_sha256": dependency_identity["sha256"],
        "optimization": "-O3; ThinLTO",
        "link_flags": "CMake IPO -flto=thin; Ninja link pool=1; source build jobs=2",
        "deployment_target": "14.0", "qt_profile": "static Qt 6.8.3; native Cocoa; unstripped function symbols",
    }
    write(work / "build-profile.json", profile)
    write(work / "input-identity.json", {
        "sdk": {"root": str(sdk.resolve()), **sdk_identity},
        "dependencies": {"root": str(prefix.resolve()), **dependency_identity},
        "static_qt_modules": inventory["modules"],
        "published_sender_comparison": "Published En.12 used cross LLVM 19.1.7. Both scored receivers use this same native Xcode compiler and SDK.",
    })


def verify_build(work, label, prefix, configured_only=False):
    build = work / "build-shared"
    entries = json.loads((build / "compile_commands.json").read_text())
    required = {"src/init.cpp", "src/scheduler.cpp", "src/validationinterface.cpp", "src/validation.cpp", "src/qt/bitcoin.cpp"}
    checked = set()
    for entry in entries:
        try:
            relative = Path(entry["file"]).relative_to(work / "active-source").as_posix()
        except ValueError:
            continue
        if relative not in required:
            continue
        flags = entry.get("arguments") or shlex.split(entry["command"])
        require("-O3" in flags and "-flto=thin" in flags, "O3/ThinLTO missing: " + relative)
        require(any(re.fullmatch(r"-mmacosx?-version-min=14\.0(?:\.0)?", flag) for flag in flags),
                "macOS 14 deployment target missing: " + relative)
        checked.add(relative)
    require(checked == required, "Missing core compile commands")
    ninja = (build / "build.ninja").read_text()
    require("pool = link" in ninja, "Serialized link pool missing")
    profile = json.loads((work / "build-profile.json").read_text())
    require(tree_identity(prefix)["sha256"] == profile["dependencies_sha256"], "Shared dependency prefix changed")
    if configured_only:
        write(work / ("configure-" + label + "-verified.json"), {"status": "passed", "sources": sorted(checked),
              "optimization": "Actual compile commands contain -O3 and -flto=thin; native SDK and macOS14 minimum are selected."})
        return
    expected = source_pins()
    source = work / "active-source"
    sha, tree = expected[label]["source"], expected[label]["tree"]
    require(command("git", "-C", str(source), "rev-parse", "HEAD") == sha, "Built source SHA changed")
    require(command("git", "-C", str(source), "rev-parse", "HEAD^{tree}") == tree, "Built source tree changed")
    require(not command("git", "-C", str(source), "status", "--porcelain", "--untracked-files=normal"), "Built source is dirty")
    info = (build / "src/bitcoin-build-info.h").read_text()
    require('#define BUILD_GIT_COMMIT "' + sha[:12] + '"' in info, "Generated build identity is stale")
    write(work / ("build-" + label + "-verified.json"), {"status": "passed", "sources": sorted(checked),
          "source": sha, "tree": tree, "generated_build_info": info.strip(),
          "incremental_reuse": "One owned source/build path; candidate recompiles changed inputs; baseline executables are snapshotted before checkout."})


def pins(work, timing, archive_sha, executable_sha):
    data = json.loads((timing / "pins.template.json").read_text())
    data["execution_authorized"] = True
    profile = json.loads((work / "build-profile.json").read_text())
    expected = source_pins()
    members = {"cli": "bin/sugarchaind", "gui": "Sugarchain-Qt.app/Contents/MacOS/Sugarchain-Qt"}
    for label in ("A", "B"):
        variant = data["variants"][label]
        require(all(variant[key] == expected[label][key] for key in ("source", "tree")), "Timing source identity changed")
        variant["build_profile"] = profile
        root = work / "packages" / label
        for mode, member in members.items():
            variant[mode] = {"member": member, "executable_sha256": digest(root / member),
                             "archive": "archive.tar.gz", "archive_sha256": digest(root / "archive.tar.gz")}
    data["sender"]["archive_sha256"] = archive_sha
    data["sender"]["executable_sha256"] = executable_sha
    for key in ("receipt", "patch"):
        source = timing / data["source_scope"][key]
        destination = work / source.name
        destination.write_bytes(source.read_bytes())
        data["source_scope"][key] = destination.name
    write(work / "pins.json", data)


if __name__ == "__main__":
    if sys.argv[1] == "pin":
        require(len(sys.argv) == 4 and sys.argv[2] in ("A", "B") and sys.argv[3] in ("source", "tree"), "Invalid pin lookup")
        print(source_pins()[sys.argv[2]][sys.argv[3]])
        raise SystemExit(0)
    action, work_raw, *rest = sys.argv[1:]
    work = Path(work_raw)
    if action == "scope":
        scope(work, Path(rest[0]))
    elif action == "inputs":
        inputs(work, *map(Path, rest))
    elif action == "qt-inventory":
        qt_inventory(work, Path(rest[0]))
    elif action == "host":
        host_receipt(work)
    elif action == "preserve-gui":
        preserve_gui_symbols(work, rest[0], *map(Path, rest[1:]))
    elif action == "verify-gui":
        verify_packaged_gui(work, rest[0], Path(rest[1]))
    elif action == "test-presence":
        test_presence(work, rest[0], Path(rest[1]))
    elif action == "unit-gates":
        unit_gates(work)
    elif action in ("verify-build", "verify-config"):
        verify_build(work, rest[0], Path(rest[1]), configured_only=action == "verify-config")
    elif action == "pins":
        pins(work, Path(rest[0]), *rest[1:])
    else:
        raise SystemExit("Unknown action")
