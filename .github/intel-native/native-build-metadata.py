#!/usr/bin/env python3
"""Verify native build inputs and create paired-measurement identities."""
import hashlib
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

GUARDS = {
    "src/init.cpp": 2,
    "src/scheduler.h": 1,
    "src/scheduler.cpp": 1,
    "src/util/task_runner.h": 1,
    "src/validationinterface.h": 1,
    "src/validationinterface.cpp": 1,
    "src/test/scheduler_tests.cpp": 1,
}
OLD = b"#if defined(__APPLE__) && defined(__aarch64__)"
NEW = b"#if defined(__APPLE__) && (defined(__aarch64__) || defined(__x86_64__))"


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
    roots = [work / "sources" / label for label in ("A", "B")]
    files = [set(command("git", "-C", str(root), "ls-files").splitlines()) for root in roots]
    require(files[0] == files[1], "Source path list changed")
    changed = []
    for relative in sorted(files[0]):
        before, after = [(root / relative).read_bytes() for root in roots]
        if before == after:
            continue
        require(relative in GUARDS, "Unreviewed source path: " + relative)
        require(before.count(OLD) == GUARDS[relative], "Unexpected guard count: " + relative)
        require(before.replace(OLD, NEW) == after, "Non-guard source edit: " + relative)
        changed.append(relative)
    require(set(changed) == set(GUARDS), "Reviewed scope differs")
    require((roots[0] / "src/validation.cpp").read_bytes() == (roots[1] / "src/validation.cpp").read_bytes(),
            "Intel backlog behavior changed")
    pins = json.loads((timing / "pins.template.json").read_text())
    for key in ("receipt", "patch"):
        require(digest(timing / pins["source_scope"][key]) == pins["source_scope"][key + "_sha256"],
                "Reviewed scope evidence hash changed")
    write(work / "source-scope.json", {"status": "passed", "paths": changed,
                                     "guard_substitutions": sum(GUARDS.values())})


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
        "deployment_target": "14.0", "qt_profile": "static Qt 6.8.3; native Cocoa",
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
    expected = {"A": ("12ed17dbb76b3d260aa24a1323ad43c91628eeb6", "a1c24722ca83e284a2215d7b660987aa210f5314"),
                "B": ("81cea22f5b64ea541bf13b7947c47c6b55795dc5", "5784d9d91c80a28b502bceb9f5aca03e0a8dc686")}
    source = work / "active-source"
    sha, tree = expected[label]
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
    members = {"cli": "bin/sugarchaind", "gui": "Sugarchain-Qt.app/Contents/MacOS/Sugarchain-Qt"}
    for label in ("A", "B"):
        variant = data["variants"][label]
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
    elif action in ("verify-build", "verify-config"):
        verify_build(work, rest[0], Path(rest[1]), configured_only=action == "verify-config")
    elif action == "pins":
        pins(work, Path(rest[0]), *rest[1:])
    else:
        raise SystemExit("Unknown action")
