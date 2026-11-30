"""Verify/extract one immutable native runtime packet and run focused suites."""
import argparse
import hashlib
import importlib.util
import json
import ntpath
import os
from pathlib import Path, PurePosixPath
import shutil
import stat
import subprocess
import sys
import zipfile

SOURCE_ATTESTATION_SHA = "1de7612b5baec8a952fdc8322d3e79b2e6594cb5dbb96739c4bde5e0b3bac9e0"
SOURCES = {"A": "4972fa975359436dae815a7214fc6a4eb66c0859", "B": "d02fb439371bcbafd957e8bc4426dc1bfc24fae4"}
FOCUSED_SHA = "ffbd8023ac7b3d5f56c642b26f5056e0ee6bc2747e5226da05e181d134f6f633"
FLOOR = 2 * 1024**3


def require(value, message):
    if not value: raise RuntimeError(message)


def sha(path):
    with path.open("rb") as source: return hashlib.file_digest(source, "sha256").hexdigest()


def save(path, value):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def within(path, parent, exists=True):
    lexical = Path(os.path.abspath(path))
    require(lexical.is_relative_to(parent) and lexical != parent, "Path outside exact owned root")
    current = lexical
    while current != parent:
        require(not current.is_symlink() and not current.is_junction(), "Link/junction in owned path")
        current = current.parent
    resolved = lexical.resolve(strict=exists)
    require(resolved.is_relative_to(parent), "Resolved path escaped exact owned root")
    return resolved


def inspect_members(archive, target):
    entries, expanded, destinations = [], 0, set()
    for member in archive.infolist():
        name = member.filename
        parts = PurePosixPath(name).parts
        require(parts, "Empty ZIP member path")
        require(name and not name.startswith(("/", "\\")) and "\\" not in name and ":" not in name and ".." not in parts, "Unsafe ZIP member path")
        require(all(not part.endswith((".", " ")) and not ntpath.isreserved(part) for part in parts), "Windows reserved or normalized ZIP member component")
        require(not stat.S_ISLNK(member.external_attr >> 16) and not (member.external_attr & 0x400), "ZIP link/reparse member rejected")
        destination = target.joinpath(*parts)
        require(destination.resolve().is_relative_to(target.resolve()), "ZIP member escapes extraction directory")
        normalized = str(destination).casefold()
        require(normalized not in destinations, "Duplicate case-insensitive ZIP member")
        destinations.add(normalized)
        expanded += member.file_size
        require(expanded <= 2 * 1024**3, "ZIP exceeds 2GiB expansion allowance")
        entries.append((member, destination))
    require(shutil.disk_usage(target.parent).free >= expanded + FLOOR, "ZIP expansion would violate 2GiB free floor")
    return entries, expanded


def source_identity(path, expected_version, expected_image_sha256):
    helper_path = Path(__file__).resolve(strict=True).parent / "win_source_attestation.py"
    require(sha(helper_path) == SOURCE_ATTESTATION_SHA, "Source attestation helper changed")
    spec = importlib.util.spec_from_file_location("pinned_windows_source_identity", helper_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.attest_image(path, expected_version, expected_image_sha256)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", required=True, type=Path)
    parser.add_argument("--manifest-sha256", required=True)
    parser.add_argument("--crt", required=True, choices=("ucrt", "msvcrt"))
    parser.add_argument("--focused-helper", required=True, type=Path)
    args = parser.parse_args()
    root = (Path(os.environ["LOCALAPPDATA"]) / "Temp" / "codex-en13-windows-20261130-164216").resolve(strict=True)
    within(Path(__file__), root)
    directory = within(args.directory, root)
    focused = within(args.focused_helper, root)
    require(sha(focused) == FOCUSED_SHA, "Focused launcher hash mismatch")
    manifest_path = directory / "runtime-manifest.json"
    require(sha(manifest_path) == args.manifest_sha256, "Runtime manifest hash mismatch")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    require(manifest.get("schema") == 1 and len(manifest["files"]) == 4, "Unexpected runtime manifest shape")
    require({(item["kind"], item["variant"]) for item in manifest["files"]} == {(kind, arm) for kind in ("product-zip", "focused-test-zip") for arm in ("A", "B")}, "Missing artifact variants")
    extracted = directory / "extracted"
    require(not extracted.exists() and not (directory / "prepare-result.json").exists(), "Packet was already prepared; never overwrite or retry")
    report = dict(status="running", crt=args.crt, manifest_sha256=args.manifest_sha256, extracted=[], versions=[], focused_units=[], scored_benchmark=False, source_attestation_helper_sha256=SOURCE_ATTESTATION_SHA)
    save(directory / "prepare-result.json", report)
    try:
        extracted.mkdir()
        programs = {}
        for item in manifest["files"]:
            require(item["crt"] == args.crt and item["source"] == SOURCES[item["variant"]], "Wrong artifact source/CRT")
            require(Path(item["name"]).name == item["name"] and item["name"].endswith(".zip"), "ZIP is not a safe leaf name")
            archive_path = within(directory / "archives" / item["name"], root)
            require(archive_path.stat().st_size == item["bytes"] and sha(archive_path) == item["sha256"], "ZIP SHA/size mismatch")
            target = extracted / Path(item["name"]).stem
            require(not target.exists(), "ZIP destination already exists")
            with zipfile.ZipFile(archive_path) as archive:
                members, expanded = inspect_members(archive, target)
                target.mkdir()
                for member, destination in members:
                    if member.is_dir(): destination.mkdir(parents=True, exist_ok=True); continue
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    with archive.open(member) as source, destination.open("xb") as output:
                        shutil.copyfileobj(source, output, 131072)
                    require(destination.stat().st_size == member.file_size, "Extracted file size mismatch")
            found = {}
            for item_exe in item["executables"]:
                executable = within(target / item_exe["relative_path"], root)
                require(executable.is_relative_to(target) and sha(executable) == item_exe["sha256"], "Extracted executable SHA mismatch")
                found[item_exe["name"]] = executable
            if item["kind"] == "focused-test-zip": require(item["mapped_non_debug_sections_identical"] is True, "Unproven stripped test executable")
            programs[(item["kind"], item["variant"])] = found
            report["extracted"].append(dict(name=item["name"], expanded_bytes=expanded, files=len(members), source=item["source"], executables=item["executables"]))
            save(directory / "prepare-result.json", report)
        for name in ("sugarchaind.exe", "sugarchain-qt.exe"):
            require(sha(programs[("product-zip", "A")][name]) != sha(programs[("product-zip", "B")][name]), "A/B product images are identical")
        for arm in ("A", "B"):
            daemon = programs[("product-zip", arm)]["sugarchaind.exe"]
            version = subprocess.run([str(daemon), "-version"], capture_output=True, timeout=15)
            text = version.stdout.decode("utf-8", errors="replace")
            expected_version = "v31.1.2-" + SOURCES[arm][:12]
            require(version.returncode == 0 and expected_version in text, "Native daemon source/version mismatch")
            product_item = next(item for item in manifest["files"] if item["kind"] == "product-zip" and item["variant"] == arm)
            pins = {entry["name"]: entry["sha256"] for entry in product_item["executables"]}
            static_sources = dict(daemon=source_identity(daemon, expected_version, pins["sugarchaind.exe"]),
                                  gui=source_identity(programs[("product-zip", arm)]["sugarchain-qt.exe"], expected_version, pins["sugarchain-qt.exe"]))
            report["versions"].append(dict(variant=arm, source=SOURCES[arm], daemon_version=text, static_source_attestation=static_sources))
            save(directory / "prepare-result.json", report)
        for arm in ("A", "B"):
            item = next(item for item in manifest["files"] if item["kind"] == "focused-test-zip" and item["variant"] == arm)
            executable = programs[("focused-test-zip", arm)]["test_bitcoin.exe"]
            output = directory / ("focused-" + arm)
            argv = [sys.executable, "-I", str(focused), "--exe", str(executable), "--output", str(output),
                    "--variant", arm, "--source", SOURCES[arm], "--sha256", item["executables"][0]["sha256"]]
            with (directory / ("focused-" + arm + ".stdout-stderr.log")).open("wb") as log:
                process = subprocess.run(argv, stdout=log, stderr=subprocess.STDOUT)
            result = json.loads((output / "focused-result.json").read_text())
            report["focused_units"].append(dict(variant=arm, status=result["status"], report=str(output / "focused-result.json"), executed_cases=len(result.get("executed_case_names", []))))
            require(result.get("launcher_sha256") == FOCUSED_SHA and result.get("all_case_entry_exit_proofs_passed") is True,
                    "Focused entry/finish proof is missing or uses an unapproved launcher")
            semantic = result.get("case_entry_exit_proofs", {}).get("queued_empty_removals_preserve_fifo_and_registration", {})
            require(semantic == dict(entered=True, skipped=False, left=True, report_passed=True), "Empty-removal semantic case did not enter, finish, and pass")
            save(directory / "prepare-result.json", report)
            require(process.returncode == 0 and result["status"] == "passed", "Native focused unit suite failed")
        report["status"] = "passed"
    except Exception as exc:
        report.update(status="failed", error=type(exc).__name__ + ": " + str(exc))
    save(directory / "prepare-result.json", report)
    print(json.dumps(dict(status=report["status"], crt=args.crt, report=str(directory / "prepare-result.json"), focused_units=report["focused_units"], error=report.get("error"))))
    return int(report["status"] != "passed")


if __name__ == "__main__":
    raise SystemExit(main())
