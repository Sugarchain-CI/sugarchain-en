#!/usr/bin/env python3
"""Verify a fully pinned cross-built shipping packet before native measurements."""
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import struct
import subprocess
import sys
import tarfile
import urllib.parse
import zipfile
from native_inputs import digest, macho_identity, require, same_code, write

HERE = Path(__file__).resolve().parent
SOURCE = '7e06690dbb717508324870a80b7272f565aa4aff'
TREE = '0cdea54941b162d86ce93577fc61535aa74a62d4'


def config():
    require(isinstance(SOURCE, str) and re.fullmatch(r"[0-9a-f]{40}", SOURCE) and
            isinstance(TREE, str) and re.fullmatch(r"[0-9a-f]{40}", TREE),
            "Final candidate source/tree pins are absent; this carrier is not executable")
    path = HERE / "packet-config.json"
    require(path.is_file(), "Final packet pins are absent; this workflow is not ready to execute")
    data = json.loads(path.read_text())
    require(data["source"] == SOURCE and data["tree"] == TREE, "Packet source pins differ")
    for key in ("packet_sha256", "manifest_sha256"):
        require(re.fullmatch(r"[0-9a-f]{64}", data[key]), "Missing exact packet digest")
    url = urllib.parse.urlsplit(data["packet_url"])
    require(url.scheme == "https" and url.hostname == "raw.githubusercontent.com" and not url.query and not url.fragment,
            "Use an immutable public Git raw packet URL")
    require(re.fullmatch(r"/[^/]+/[^/]+/[0-9a-f]{40}/[^\s]+", url.path), "Packet URL must contain an exact Git commit")
    return data


def safe_member(root, name):
    member = PurePosixPath(name)
    require(not member.is_absolute() and ".." not in member.parts and str(member) == name, "Unsafe packet member")
    return root.joinpath(*member.parts)


def read_manifest(work):
    pins = config()
    root = work / "packet"
    path = root / "packet-manifest.json"
    require(digest(path) == pins["manifest_sha256"], "Packet manifest differs")
    data = json.loads(path.read_text())
    require(data["source"] == SOURCE and data["tree"] == TREE and data["architecture"] == "x86_64", "Wrong product identity")
    require(data["compiler_core_version"] == "19.1.7", "Shipping compiler is not the verified LLVM19 profile")
    require(data["optimization"] == "O3; ThinLTO" and data["minimum_macos"] == "14.0", "Shipping build flags differ")
    for name, identity in data["files"].items():
        path = safe_member(root, name)
        require(path.is_file() and path.stat().st_size == identity["bytes"] and digest(path) == identity["sha256"],
                "Packet file differs: " + name)
    return data


def extract(work):
    pins = config()
    require(digest(work / "cross-packet.tar.gz") == pins["packet_sha256"], "Downloaded packet differs")
    root = work / "packet"
    require(not root.exists(), "Never replace packet inputs")
    root.mkdir()
    with tarfile.open(work / "cross-packet.tar.gz") as archive:
        for member in archive:
            path = safe_member(root, member.name)
            if member.isdir():
                path.mkdir(parents=True, exist_ok=True)
            else:
                require(member.isfile(), "Packet contains a link or special file")
                path.parent.mkdir(parents=True, exist_ok=True)
                require(not path.exists(), "Duplicate packet member")
                with archive.extractfile(member) as source, path.open("wb") as target:
                    shutil.copyfileobj(source, target)
                path.chmod(member.mode & 0o755)
    manifest = read_manifest(work)
    actual = {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}
    require(actual == set(manifest["files"]) | {"packet-manifest.json"}, "Packet contains unlisted files")
    write(work / "packet-verification.json", {"status": "passed", "source": SOURCE, "tree": TREE,
          "packet_sha256": pins["packet_sha256"], "manifest_sha256": pins["manifest_sha256"],
          "compiler_core_version": "19.1.7", "scored_policy": "Exact shipping bytes; no recompilation or resigning"})


def sections(path):
    data = path.read_bytes()
    require(data[:4] == b"\xcf\xfa\xed\xfe", "Expected thin 64-bit Mach-O")
    header = struct.unpack_from("<IiiIIIII", data)
    require(header[1] == 0x01000007 and header[3] == 2, "Expected Intel executable")
    result, libraries, minimum, offset = {}, [], None, 32
    for _ in range(header[4]):
        command, size = struct.unpack_from("<II", data, offset)
        require(size >= 8 and offset + size <= 32 + header[5], "Malformed Mach-O command")
        if command == 0x32:
            platform, version = struct.unpack_from("<II", data, offset + 8)
            require(platform == 1, "Wrong Mach-O platform")
            minimum = f"{version >> 16}.{(version >> 8) & 255}"
        elif command == 0x24:
            version = struct.unpack_from("<I", data, offset + 8)[0]
            minimum = f"{version >> 16}.{(version >> 8) & 255}"
        elif (command & 0x7fffffff) in (0xc, 0x18, 0x1f, 0x23):
            start = offset + struct.unpack_from("<I", data, offset + 8)[0]
            end = data.index(b"\0", start, offset + size)
            libraries.append(data[start:end].decode())
        if command == 0x19:
            count = struct.unpack_from("<I", data, offset + 64)[0]
            for index in range(count):
                part = offset + 72 + index * 80
                require(part + 80 <= offset + size, "Section exceeds load command")
                name = data[part:part + 16].rstrip(b"\0").decode()
                segment = data[part + 16:part + 32].rstrip(b"\0").decode()
                address, length, file_offset = struct.unpack_from("<QQI", data, part + 32)
                flags = struct.unpack_from("<I", data, part + 64)[0]
                if segment not in ("__DWARF", "__LINKEDIT") and (flags & 255) not in (1, 0xc, 0x12):
                    require(file_offset + length <= len(data), "Section exceeds executable")
                    result[segment + "," + name] = {"vm_address": address, "bytes": length,
                        "sha256": hashlib.sha256(data[file_offset:file_offset + length]).hexdigest()}
        offset += size
    require(minimum == "14.0", "Unexpected minimum macOS")
    require(libraries and all(name.startswith(("/usr/lib/", "/System/Library/Frameworks/")) for name in libraries),
            "Non-system runtime dependency")
    return result


def verify_program(path, expected, exact_hash=True):
    if exact_hash: require(digest(path) == expected["sha256"], "Executable bytes differ")
    identity = macho_identity(path)
    require(identity["uuid"].replace("-", "") == expected["uuid"].replace("-", "").lower(), "Mach-O UUID differs")
    actual = sections(path)
    require("__TEXT,__text" in expected["runtime_sections"], "Missing code-section attestation")
    for key, value in expected["runtime_sections"].items():
        if "sha256" in value:
            require(actual.get(key) == value, "Runtime section differs: " + key)
    return identity


def prepare(work):
    manifest = read_manifest(work)
    packet = work / "packet"
    cli = manifest["programs"]["cli"]
    scored = work / "scored"
    scored.mkdir()
    cli_path = scored / "sugarchaind"
    with tarfile.open(packet / cli["archive"]) as archive:
        member = archive.getmember(cli["archive_member"])
        require(member.isfile(), "Shipping daemon is not a regular file")
        with archive.extractfile(member) as source, cli_path.open("wb") as target: shutil.copyfileobj(source, target)
    cli_path.chmod(0o755)
    gui = manifest["programs"]["gui"]
    with zipfile.ZipFile(packet / gui["archive"]) as archive:
        for member in archive.infolist():
            safe_member(scored, member.filename.rstrip("/"))
            require(not stat.S_ISLNK(member.external_attr >> 16), "Unexpected symbolic link in static shipping app")
    subprocess.run(["/usr/bin/ditto", "-x", "-k", str(packet / gui["archive"]), str(scored)], check=True, capture_output=True)
    app = scored / "Sugarchain-Qt.app"
    gui_path = app / "Contents/MacOS/Sugarchain-Qt"
    verify_program(cli_path, cli)
    verify_program(gui_path, gui)
    subprocess.run(["/usr/bin/codesign", "--verify", "--strict", str(cli_path)], check=True, capture_output=True)
    subprocess.run(["/usr/bin/codesign", "--verify", "--deep", "--strict", str(app)], check=True, capture_output=True)
    write(work / "shipping-identities.json", {"status": "passed", "cli": {"path": str(cli_path), **cli},
          "gui": {"path": str(gui_path), **gui}, "source": SOURCE, "tree": TREE, "scored_binaries_resigned": False})
    provenance = json.loads((packet / "macos-x86_64-provenance.json").read_text())
    compile_profile = json.loads((packet / "profile.json").read_text())
    write(work / "shipping-build-profile.json", {"source": SOURCE, "tree": TREE,
          "actual_compiler": (packet / "clang-version.txt").read_text(),
          "actual_linker": (packet / "linker-version.txt").read_text(),
          "optimization": manifest["optimization"], "minimum_macos": manifest["minimum_macos"],
          "sdk_archive_sha256": provenance["sdk_archive_sha256"],
          "compile_profile_sha256": digest(packet / "profile.json"),
          "checked_compile_roles": [{key: row[key] for key in ("role", "effective_optimization", "effective_ipo", "target")}
                                    for row in compile_profile["checks"]],
          "execution": "Native x86_64; actual shipping cross-LLVM19.1.7 binaries; no emulation"})
    tests = manifest["programs"]["tests"]
    raw_test = packet / tests["file"]
    original = verify_program(raw_test, tests)
    test_path = work / "test_bitcoin"
    shutil.copy2(raw_test, test_path); test_path.chmod(0o755)
    subprocess.run(["/usr/bin/codesign", "--force", "--sign", "-", str(test_path)], check=True, capture_output=True)
    subprocess.run(["/usr/bin/codesign", "--verify", "--strict", str(test_path)], check=True, capture_output=True)
    signed = verify_program(test_path, tests, False)
    require(same_code(original, signed), "Test signing changed code")
    write(work / "test-identity.json", {"status": "passed", "source": SOURCE, "input": original, "executed": signed})


def profile_app(work):
    manifest = read_manifest(work)
    raw_info = manifest["programs"]["profile_gui"]
    require(manifest["programs"]["gui"]["runtime_sections"] == raw_info["runtime_sections"],
            "Profile and shipping GUI full runtime-section attestations differ")
    raw = work / "packet" / raw_info["file"]
    verify_program(raw, raw_info)
    original_app = work / "scored/Sugarchain-Qt.app"
    destination = work / "profile/Sugarchain-Qt.app"
    destination.parent.mkdir()
    shutil.copytree(original_app, destination, symlinks=True)
    executable = destination / "Contents/MacOS/Sugarchain-Qt"
    require(executable.resolve() != (original_app / "Contents/MacOS/Sugarchain-Qt").resolve(), "Profile app aliases shipping app")
    shipping_identity = verify_program(original_app / "Contents/MacOS/Sugarchain-Qt", manifest["programs"]["gui"])
    raw_identity = macho_identity(raw)
    require(same_code(shipping_identity, raw_identity) and raw_identity["named_text_symbols"] > 1000, "Profile symbols do not match shipping code")
    shutil.copy2(raw, executable)
    subprocess.run(["/usr/bin/codesign", "--force", "--deep", "--sign", "-", str(destination)], check=True, capture_output=True)
    subprocess.run(["/usr/bin/codesign", "--verify", "--deep", "--strict", str(destination)], check=True, capture_output=True)
    identity = verify_program(executable, raw_info, False)
    require(identity["named_text_symbols"] == raw_identity["named_text_symbols"], "Profile function symbols were lost")
    archive = work / "profile/profile-app.tar.gz"
    with tarfile.open(archive, "w:gz") as output: output.add(destination, arcname="Sugarchain-Qt.app")
    write(work / "profile-identity.json", {"status": "passed", "path": str(executable), "sha256": digest(executable),
          "archive_sha256": digest(archive), "source": SOURCE, "identity": identity, "shipping_code_identity": shipping_identity})
    verify_program(original_app / "Contents/MacOS/Sugarchain-Qt", manifest["programs"]["gui"])


if __name__ == "__main__":
    action, *arguments = sys.argv[1:]
    if action == "config": print(json.dumps(config(), separators=(",", ":")))
    elif action == "url": print(config()["packet_url"])
    elif action == "extract": extract(Path(arguments[0]))
    elif action == "prepare": prepare(Path(arguments[0]))
    elif action == "profile": profile_app(Path(arguments[0]))
    else: raise SystemExit("Unknown packet action")
