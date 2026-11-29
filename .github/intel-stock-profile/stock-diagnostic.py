#!/usr/bin/env python3
"""Profile the verified published Intel Cocoa binary without compiling."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import platform
import struct
import subprocess
import sys
import uuid

HERE = Path(__file__).resolve().parent
SOURCE = "12ed17dbb76b3d260aa24a1323ad43c91628eeb6"
TREE = "a1c24722ca83e284a2215d7b660987aa210f5314"
CLI_ARCHIVE = "sugarchain-en-31.1.2-macos-x86_64-cli.tar.gz"
GUI_ARCHIVE = "sugarchain-en-31.1.2-macos-x86_64.zip"
ARCHIVES = {CLI_ARCHIVE: "af0509f58fdd1cb4b4ab01c36d70694ded68ee27d3c620bc7145b2b020bcc742",
            GUI_ARCHIVE: "786f39f9deeaab27f9dcb76d0c8554f9ace10cbe883d92b11c74673f3d76283a"}
SENDER_SHA = "3ad355587749716c2aa38bc4747e0a31ec044515087b9b4d22b5d2f0e2a4bdd0"
IMAGE = {"uuid": "4c4c4424-5555-3144-a13c-83c4f51cb2e3",
         "executable_sha256": "e14e84a73de86151de0a71b069ebbf2f7a955843cc1013c895f040b318714f45",
         "text_section_sha256": "9bcde76d4b39a5ae8969d2d737e0d4eba2ae9b8bf7ea72d764f3d9bf1a165332",
         "text_section_address": 4294992752, "text_section_bytes": 23501440}


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def write(path, data):
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def verify_inputs(work):
    manifest = json.loads((HERE / "inputs-sha256.json").read_text())
    for relative, expected in manifest.items():
        path = (HERE / relative).resolve(strict=True)
        require(path.is_relative_to(HERE), "Diagnostic input escapes its directory")
        require(digest(path) == expected, "Frozen diagnostic input changed: " + relative)
    write(work / "input-verification.json", {"status": "passed", "files": manifest})


def verify_archives(work):
    for name, expected in ARCHIVES.items():
        require(digest(work / "assets" / name) == expected, "Published archive hash differs: " + name)
    write(work / "archive-verification.json", {"status": "passed", "tag": "v31.1.2-en.12",
          "source": SOURCE, "tree": TREE, "archives": ARCHIVES})


def image_identity(path):
    data = path.read_bytes()
    require(data[:4] == b"\xcf\xfa\xed\xfe", "Published receiver is not thin 64-bit Mach-O")
    header = struct.unpack_from("<IiiIIIII", data)
    require(header[1] == 0x01000007 and header[3] == 2, "Expected an Intel MH_EXECUTE receiver")
    result = {"executable_sha256": hashlib.sha256(data).hexdigest()}
    offset = 32
    for _ in range(header[4]):
        command, size = struct.unpack_from("<II", data, offset)
        require(size >= 8 and offset + size <= 32 + header[5], "Malformed Mach-O load command")
        if command == 0x1b:
            result["uuid"] = str(uuid.UUID(bytes=data[offset + 8:offset + 24]))
        elif command == 0x19:
            sections = struct.unpack_from("<I", data, offset + 64)[0]
            for index in range(sections):
                section = offset + 72 + 80 * index
                require(section + 80 <= offset + size, "Mach-O section exceeds command")
                name = data[section:section + 16].rstrip(b"\0")
                segment = data[section + 16:section + 32].rstrip(b"\0")
                if (segment, name) == (b"__TEXT", b"__text"):
                    address, length, file_offset = struct.unpack_from("<QQI", data, section + 32)
                    require(file_offset + length <= len(data), "Text section exceeds receiver file")
                    result.update(text_section_address=address, text_section_bytes=length,
                        text_section_sha256=hashlib.sha256(data[file_offset:file_offset + length]).hexdigest())
        offset += size
    require(result == IMAGE, "Published receiver UUID/code identity differs from the offline symbol map")
    return result


def identities(work):
    require(platform.system() == "Darwin" and platform.machine() == "x86_64", "Native Intel macOS required")
    sender = work / "sender/sugarchain-en-31.1.2-macos-x86_64-cli/bin/sugarchaind"
    app = work / "gui/Sugarchain-Qt.app"
    receiver = app / "Contents/MacOS/Sugarchain-Qt"
    require(digest(sender) == SENDER_SHA, "Published sender executable changed")
    identity = image_identity(receiver)
    subprocess.run(["/usr/bin/codesign", "--verify", "--strict", str(sender)], check=True, capture_output=True)
    subprocess.run(["/usr/bin/codesign", "--verify", "--deep", "--strict", str(app)], check=True, capture_output=True)
    host = {"platform": platform.platform(), "uname_arch": platform.machine(),
            "sw_vers": subprocess.check_output(["/usr/bin/sw_vers"], text=True).strip(),
            "runner_image": os.environ.get("ImageVersion"), "run_id": os.environ.get("GITHUB_RUN_ID"), "sysctl": {}}
    for key in ("hw.model", "machdep.cpu.brand_string", "hw.logicalcpu", "hw.physicalcpu", "hw.memsize", "sysctl.proc_translated"):
        probe = subprocess.run(["/usr/sbin/sysctl", "-n", key], text=True, capture_output=True)
        host["sysctl"][key] = {"value": probe.stdout.strip(), "returncode": probe.returncode,
                               "error": probe.stderr.strip()[:160] if probe.returncode else None}
    require(host["sysctl"]["sysctl.proc_translated"]["value"] != "1", "Translated execution is prohibited")
    write(work / "stock-image.json", identity)
    write(work / "host-receipt.json", host)
    print("INTEL_STOCK_IMAGE_JSON=" + json.dumps(identity, separators=(",", ":")), flush=True)


def profiles(work):
    frozen = HERE / "frozen"
    helpers = load(frozen / "native-intel-paired.py", "frozen_pair_receipts")
    sender = work / "sender/sugarchain-en-31.1.2-macos-x86_64-cli/bin/sugarchaind"
    receiver = work / "gui/Sugarchain-Qt.app/Contents/MacOS/Sugarchain-Qt"
    report = {"status": "running", "scored": False, "source": SOURCE, "tree": TREE,
              "published_tag": "v31.1.2-en.12", "comparison": None, "mainnet_projection": None, "cases": []}
    try:
        for number in (1, 2):
            name = "stock-gui-profile-" + str(number)
            directory = work / name
            isolated = work / (name + "-home")
            isolated.mkdir(mode=0o700)
            env = {key: value for key, value in os.environ.items() if not key.startswith(("DYLD_", "QT_", "XDG_"))}
            env.update(HOME=str(isolated), CFFIXED_USER_HOME=str(isolated), QT_QPA_PLATFORM="cocoa")
            command = [sys.executable, "-B", str(frozen / "regtest-native-ab.py"),
                "--common", str(frozen / "en8-regtest-presync.py"), "--resources", str(frozen / "resource_metrics.py"),
                "--sender", str(sender), "--receiver", str(receiver), "--fixture", str(work / "regtest-100000.dat"),
                "--fixture-info", str(HERE / "fixture/fixture-info.json"), "--work-dir", str(directory),
                "--platform", "macos", "--arch", "x86_64", "--trials", "1", "--trial-seconds", "300",
                "--archive-sha256", ARCHIVES[GUI_ARCHIVE], "--runtime-label", "v31.1.2-en.12",
                "--runtime-source", SOURCE, "--runtime-tree", TREE, "--sender-runtime-source", SOURCE,
                "--sender-sha256", SENDER_SHA, "--receiver-sha256", IMAGE["executable_sha256"],
                "--gui", "--gui-arg=-choosedatadir=0", "--profiler", str(frozen / "sample-owned-macos.py")]
            with (work / "logs" / (name + ".log")).open("wb") as log:
                finished = subprocess.run(command, env=env, stdout=log, stderr=subprocess.STDOUT)
            receipt = json.loads((directory / "result.json").read_text())
            require(len(receipt.get("cases", [])) == 1, "Missing unique diagnostic case")
            case = receipt["cases"][0]
            compact = {"name": name, "scored": False, "profiled": True, "driver_exit_code": finished.returncode,
                       **helpers.compact(case)}
            report["cases"].append(compact)
            write(work / "stock-diagnostic-result.json", report)
            print("INTEL_STOCK_CASE_JSON=" + json.dumps(compact, separators=(",", ":")), flush=True)
            require(finished.returncode == 0 and receipt.get("status") == "passed" and receipt.get("profiled") is True,
                    "Published stock profile failed its normal correctness gates")
            require(case.get("status") == "passed" and helpers.clean(case), "Owned node cleanup was not verified; no next case")
            require(case.get("two_header_passes_verified") is True and case.get("profile", {}).get("status") == "passed",
                    "Missing PRESYNC or scoped sample proof")
        report["status"] = "passed"
    except Exception as exc:
        report.update(status="failed", error=type(exc).__name__ + ": " + str(exc))
        raise
    finally:
        write(work / "stock-diagnostic-result.json", report)


def emit(work):
    summary = ["# Published Intel Cocoa diagnostic", "", "Two unscored stock En.12 profiles. No compilation or performance comparison.", ""]
    for name in ("archive-verification.json", "stock-image.json", "host-receipt.json", "stock-diagnostic-result.json"):
        path = work / name
        if path.is_file():
            value = json.loads(path.read_text())
            print("INTEL_STOCK_EVIDENCE_JSON=" + json.dumps({"file": name, "value": value}, separators=(",", ":")))
            if name == "stock-diagnostic-result.json":
                summary.append("Status: " + value["status"])
    stages = work / "stages.jsonl"
    if stages.is_file():
        for line in stages.read_text().splitlines():
            print("INTEL_STOCK_STAGE_JSON=" + line)
    for path in sorted(work.glob("stock-gui-profile-*/**/receiver-sample.txt"))[:2]:
        raw = path.read_bytes()
        limit = 1024 * 1024
        marker = b"\n[EXPLICITLY TRUNCATED]\n"
        exported = raw if len(raw) <= limit else raw[:limit - 65536 - len(marker)] + marker + raw[-65536:]
        identity_lines = [line for line in raw.decode("utf-8", errors="replace").splitlines()
                          if "Sugarchain-Qt" in line or IMAGE["uuid"] in line.lower()]
        metadata = {"path": str(path.relative_to(work)), "original_bytes": len(raw),
                    "original_sha256": hashlib.sha256(raw).hexdigest(), "truncated": len(raw) > limit,
                    "exported_bytes": len(exported), "own_image_lines": identity_lines[-12:]}
        print("INTEL_STOCK_SAMPLE_EXPORT_JSON=" + json.dumps(metadata, separators=(",", ":")))
        print("INTEL_STOCK_SAMPLE_BEGIN " + str(path.relative_to(work)))
        print(exported.decode("utf-8", errors="replace"))
        print("INTEL_STOCK_SAMPLE_END")
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as stream:
            stream.write("\n".join(summary) + "\n")


if __name__ == "__main__":
    action, directory = sys.argv[1:]
    work = Path(directory).resolve()
    {"verify-inputs": verify_inputs, "verify-archives": verify_archives, "identities": identities,
     "profiles": profiles, "emit": emit}[action](work)
