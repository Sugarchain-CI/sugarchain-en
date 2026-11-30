#!/usr/bin/env python3
"""Verify the published En.12 baseline without recompiling or resigning it."""
import importlib.util
import json
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tarfile
import zipfile
from native_inputs import digest, require, write

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("packet_helper", HERE / "packet-helper.py")
helper = importlib.util.module_from_spec(spec)
spec.loader.exec_module(helper)
SOURCE = "12ed17dbb76b3d260aa24a1323ad43c91628eeb6"
TREE = "a1c24722ca83e284a2215d7b660987aa210f5314"


def pins():
    data = json.loads((HERE / "baseline-pins.json").read_text())
    require(data["source"] == SOURCE and data["tree"] == TREE, "Wrong published baseline")
    return data


def prepare(work):
    data = pins()
    matched = json.loads((HERE / "matched-build-profile.json").read_text())
    require(matched["status"] == "matched-build-profiles" and matched["baseline_source"] == SOURCE,
            "Missing actual matched baseline receipts")
    manifest = helper.read_manifest(work)
    require(manifest["compiler_core_version"] == data["compiler_core_version"] == "19.1.7", "Compiler core differs")
    for filename, field in (("profile.json", "profile_sha256"), ("clang-version.txt", "compiler_version_sha256"),
                            ("linker-version.txt", "linker_version_sha256")):
        require(digest(work / "packet" / filename) == data[field] == matched["files"][filename]["a_sha256"] ==
                matched["files"][filename]["b_sha256"], "Matched build-profile bytes differ")
    provenance = json.loads((work / "packet/macos-x86_64-provenance.json").read_text())
    require(provenance["sdk_archive_sha256"] == data["sdk_archive_sha256"], "Baseline/candidate SDK differs")
    cli_archive, gui_archive = work / "baseline-cli.tar.gz", work / "baseline-gui.zip"
    require(digest(cli_archive) == data["cli"]["archive_sha256"] and digest(gui_archive) == data["gui"]["archive_sha256"],
            "Published baseline archive differs")
    root = work / "baseline"
    root.mkdir()
    daemon = root / "bin/sugarchaind"
    daemon.parent.mkdir()
    with tarfile.open(cli_archive) as archive:
        member = archive.getmember(data["cli"]["archive_member"])
        require(member.isfile(), "Daemon archive member is not regular")
        with archive.extractfile(member) as source, daemon.open("wb") as target: shutil.copyfileobj(source, target)
    daemon.chmod(0o755)
    with zipfile.ZipFile(gui_archive) as archive:
        for item in archive.infolist():
            helper.safe_member(root, item.filename.rstrip("/"))
            require(not stat.S_ISLNK(item.external_attr >> 16), "Unexpected static baseline-app symlink")
    subprocess.run(["/usr/bin/ditto", "-x", "-k", str(gui_archive), str(root)], check=True, capture_output=True)
    app = root / "Sugarchain-Qt.app"
    gui = app / "Contents/MacOS/Sugarchain-Qt"
    helper.verify_program(daemon, data["cli"])
    helper.verify_program(gui, data["gui"])
    subprocess.run(["/usr/bin/codesign", "--verify", "--strict", str(daemon)], check=True, capture_output=True)
    subprocess.run(["/usr/bin/codesign", "--verify", "--deep", "--strict", str(app)], check=True, capture_output=True)
    write(work / "baseline-identities.json", {"status": "passed", "source": SOURCE, "tree": TREE,
          "cli": {**data["cli"], "path": str(daemon)}, "gui": {**data["gui"], "path": str(gui)},
          "resigned": False, "recompiled": False, "matched_profile_sha256": data["profile_sha256"]})


if __name__ == "__main__":
    action, *args = sys.argv[1:]
    if action == "url": print(pins()[args[0]]["url"])
    elif action == "prepare": prepare(Path(args[0]))
    else: raise SystemExit("Unknown baseline action")
