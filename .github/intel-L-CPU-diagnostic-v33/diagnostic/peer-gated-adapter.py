#!/usr/bin/env python3
"""Measure stock En.8 Regtest 100,000 synchronization with debug disabled at launch."""

import argparse
from contextlib import contextmanager
import hashlib
import http.client
import importlib.util
import json
import math
from pathlib import Path
import platform
import re
import subprocess
import sys
import time

COMMON_SHA = "b6aa14b646717eaca591fbb352aa7503e379dc8dc4d8f0a85cb3a22c4e944851"
MIN_TWO_PASS_HEADERS_BYTES = 16_200_000
MAX_TWO_PASS_HEADERS_BYTES = 16_210_000
COUNTERS = ("cpu_user_seconds", "cpu_system_seconds", "read_bytes", "write_bytes")
LINUX_COUNTERS = ("rchar", "wchar", "syscr", "syscw")


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def write_json(path, document):
    stage = path.with_suffix(".tmp")
    stage.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    stage.replace(path)


# Exact local dependencies of this relocated diagnostic entrypoint. The accepted
# comparison entrypoint remains byte-identical in frozen/.
TRUSTED_LOCAL_IMPORTS = {'frozen/resource_metrics.py': 'e4f2e41ec321303f0ddefcef9eac5f1277afc34ca70cfc5d573e55008b726814', 'frozen/resource_macos.py': '35978058c6ce4bb9c4a4ef838d36c39dce7eeec71d2709d0a08748722cd9e643', 'frozen/resource_linux.py': '26a40740e4c927e1cc210fda5887b32eecf2a4f881869915fada52858b12b23a', 'frozen/resource_windows.py': '8b1e4d457b36ef0893776f4624fafa4f3b20a08c58fff3f46834c1b250203d6d', 'profile-owned-L-5s.py': '6cc0f5e9a6c77c8be9c7a5c80b4aba55634d364a10b2c399a337d71d63559913', 'notify_start_fd.py': 'b8c199b6e0ad4622a254f731b0ab5a5050a2989230ec315ed683edd686e0266f'}


@contextmanager
def trusted_local_imports():
    root = Path(__file__).resolve().parent.parent
    for relative, pin in TRUSTED_LOCAL_IMPORTS.items():
        target = root / relative
        require(target.is_file() and not target.is_symlink() and target.resolve() == target,
                "Untrusted local dependency path")
        require(hashlib.sha256(target.read_bytes()).hexdigest() == pin, "Local dependency SHA-256 differs")
    expected = {Path(n).stem: (root / n) for n in TRUSTED_LOCAL_IMPORTS}
    for name, target in expected.items():
        loaded = sys.modules.get(name)
        require(loaded is None or Path(getattr(loaded, "__file__", "")).resolve() == target,
                "Conflicting preloaded local dependency origin")
    previous = list(sys.path)
    try:
        sys.path[:] = [str(root / "frozen"), str(root), *previous]
        yield
        for name, target in expected.items():
            loaded = sys.modules.get(name)
            require(loaded is None or Path(getattr(loaded, "__file__", "")).resolve() == target,
                    "Loaded local dependency has an untrusted origin")
    finally:
        sys.path[:] = previous


def load_module(path, name, digest=None):
    path = path.resolve(strict=True)
    if digest:
        with path.open("rb") as src:
            require(hashlib.file_digest(src, "sha256").hexdigest() == digest, "Common harness SHA-256 mismatch")
    spec = importlib.util.spec_from_file_location(name, path)
    require(spec is not None and spec.loader is not None, f"Cannot load module {path}")
    module = importlib.util.module_from_spec(spec)
    if name in ("resource_metrics", "native_scoped_profiler"):
        expected = Path(__file__).resolve().parent.parent / ("frozen/resource_metrics.py" if name == "resource_metrics" else "profile-owned-L-5s.py")
        require(path == expected, "Only the pinned local resource/profiler module is admitted")
        with trusted_local_imports():
            spec.loader.exec_module(module)
    else:
        spec.loader.exec_module(module)
    return module


def normal_node(m, *args, **kwargs):
    node = m.Node(*args, **kwargs)
    require(node.argv.count("-debug=net") == 1, "Expected one debug option from the pinned common harness")
    node.argv[node.argv.index("-debug=net")] = "-debug=0"
    return node


def sample(module, node):
    pid = node.proc.pid
    data = module.sample(pid)
    require(isinstance(data, dict) and data.get("pid", pid) == pid, "Resource sample has the wrong child identity")
    require(type(data.get("process_start_identity")) in (str, int) and bool(data["process_start_identity"]),
            "Resource sample lacks process creation identity")
    require(isinstance(data.get("io_byte_semantics"), str) and bool(data["io_byte_semantics"]),
            "Resource sample lacks I/O semantics")
    for name in COUNTERS:
        value = data.get(name)
        if name.endswith("_bytes"):
            valid = type(value) is int and value >= 0
        else:
            valid = type(value) in (int, float) and math.isfinite(value) and value >= 0
        require(valid, f"Missing or invalid resource counter {name}")
    return {**data, "pid": pid}


def delta(before, after):
    for name in ("pid", "process_start_identity", "io_byte_semantics"):
        require(before[name] == after[name], f"Resource identity mismatch: {name}")
    fields = [*COUNTERS, *(key for key in LINUX_COUNTERS if key in before and key in after)]
    values = {key: after[key] - before[key] for key in fields}
    require(all(value >= 0 for value in values.values()), "Resource counters decreased")
    return values


def peer_observation(receiver, sender, cap):
    peers = receiver.rpc("getpeerinfo", timeout=cap)
    require(isinstance(peers, list) and len(peers) <= 1, "Unexpected extra or invalid peers")
    if not peers:
        return None
    p = peers[0]
    require(p["addr"] == f"127.0.0.1:{sender.p2p_port}" and p["inbound"] is False,
            "The receiver is connected to an unexpected peer")
    require(type(p["id"]) is int and p["id"] >= 0, "Invalid RPC peer identity")
    count = p["bytesrecv_per_msg"].get("headers", 0)
    require(type(count) is int and count >= 0, "Invalid received HEADERS bytes")
    height = p["presynced_headers"]
    require(type(height) is int and -1 <= height <= 100_000, "Invalid peer PRESYNC height")
    return {
        "peer_id": p["id"], "address": p["addr"], "transport": p["transport_protocol_type"],
        "presynced_headers": height, "accepted_headers": p["synced_headers"],
        "header_bytes": count, "seconds_since_launch": time.perf_counter() - receiver.started,
    }


def verify_two_passes(early, endpoint):
    require(early is not None and endpoint is not None, "Missing early and final same-peer header observations")
    for field in ("peer_id", "address", "transport"):
        require(early[field] == endpoint[field], "PRESYNC and final HEADERS evidence belong to different peers")
    require(early["transport"] in ("v1", "v2"), "Unknown completed peer transport")
    require(0 < early["presynced_headers"] < 100_000 and 81 * early["presynced_headers"] <= early["header_bytes"],
            "Missing positive bounded in-progress PRESYNC evidence")
    require(early["header_bytes"] < MIN_TWO_PASS_HEADERS_BYTES, "Early sample already saw both header passes")
    require(endpoint["presynced_headers"] == -1 and endpoint["accepted_headers"] == 100_000,
            "Expected peer PRESYNC to finish and its accepted header height to reach 100,000")
    require(MIN_TWO_PASS_HEADERS_BYTES <= endpoint["header_bytes"] <= MAX_TWO_PASS_HEADERS_BYTES,
            f"HEADERS byte total does not account for two full passes: {endpoint['header_bytes']}")
    require(early["seconds_since_launch"] < endpoint["seconds_since_launch"], "Peer samples are out of order")


def await_tip(m, receiver, sender, info, cap_seconds, observation, on_full_headers, on_first_rpc=None, on_endpoint=None):
    deadline = receiver.started + cap_seconds
    last_rpc_error = None
    last_state = None
    while (remaining := deadline - time.perf_counter()) > 0:
        require(receiver.proc.poll() is None and sender.proc.poll() is None,
                "An owned node exited before the synchronized endpoint")
        try:
            state = receiver.rpc("getblockchaininfo", timeout=min(1.0, remaining))
        except (OSError, http.client.HTTPException, m.RpcError) as exc:
            last_rpc_error = str(exc)
        else:
            observed = time.perf_counter()
            require(state["chain"] == "regtest" and 0 <= state["blocks"] <= state["headers"] <= m.HEIGHT,
                    "Unexpected chain or heights from receiver RPC")
            last_state = {"blocks": state["blocks"], "headers": state["headers"],
                          "initialblockdownload": state["initialblockdownload"],
                          "seconds_since_launch": observed - receiver.started,
                          "observed_utc_ns": time.time_ns()}
            if "first_rpc" not in observation:
                observation["first_rpc"] = last_state
                if on_first_rpc is not None:
                    on_first_rpc(observed)
            if state["headers"] == m.HEIGHT:
                if "first_full_headers" not in observation:
                    require("presync" in observation, "Full headers reached before a positive PRESYNC sample was observed")
                    require(state["blocks"] < m.HEIGHT and state["initialblockdownload"] is True,
                            "Full headers were first observed after body transfer completed")
                    observation["first_full_headers"] = last_state
                    on_full_headers()
            elif "presync" not in observation:
                observation["early_peer_rpc_calls"] += 1
                try:
                    sample_peer = peer_observation(receiver, sender, min(1.0, max(0.001, deadline - time.perf_counter())))
                except (OSError, http.client.HTTPException, m.RpcError) as exc:
                    last_rpc_error = str(exc)
                else:
                    if sample_peer and 0 < sample_peer["presynced_headers"] < m.HEIGHT:
                        # v2 may still be negotiating during initial RPC samples.
                        if sample_peer["transport"] in ("v1", "v2"):
                            sample_peer["last_observed_accepted_header_height"] = state["headers"]
                            observation["presync"] = sample_peer
            if state["initialblockdownload"] is False:
                require(state["blocks"] == state["headers"] == m.HEIGHT and observed <= deadline,
                        "IBD cleared outside the pinned height/deadline")
                require(state["bestblockhash"] == info["tip"] and state["chainwork"] == info["chainwork"],
                        "IBD cleared at unexpected tip or cumulative work")
                observation["endpoint"] = {**last_state, "startup_to_ibd_clear_seconds": observed - receiver.started,
                                           "bestblockhash": state["bestblockhash"], "chainwork": state["chainwork"]}
                if on_endpoint is not None:
                    on_endpoint(observed)
                return
        time.sleep(0.025 if "presync" in observation else 0.0125)
    raise TimeoutError(f"Target not reached in {cap_seconds}s, last progress {last_state}, last RPC error {last_rpc_error}")


def info_log(node, source, receiver=False):
    debug_options = 0
    net_debug = 0
    sources = []
    overridden_defaults = []
    plain_ibd = []
    final_tip = []
    with node.debug.open(encoding="utf-8", errors="replace") as stream:
        for number, line in enumerate(stream, 1):
            match = re.search(r"Sugarchain En version v31\.1\.2-([a-f0-9]{12}) ", line)
            if match:
                sources.append(match.group(1))
            match = re.search(r"Command-line arg: (dbcache|par|parpow|blocksxor)=", line)
            if match:
                overridden_defaults.append(match.group(1))
            if 'Command-line arg: debug="0"' in line:
                debug_options += 1
            if " [net] " in line:
                net_debug += 1
            if receiver:
                if "Leaving InitialBlockDownload (latching to false)" in line:
                    plain_ibd.append({"line": number, "utc": line.split(" ", 1)[0]})
                if f"UpdateTip: new best={node.fixture_tip} height=100000 " in line:
                    final_tip.append({"line": number, "utc": line.split(" ", 1)[0]})
    require(debug_options == 1 and net_debug == 0, "Expected debug=0 from startup and no network debug lines")
    require(sources == [source[:12]], "Runtime log differs from the pinned package source")
    require(not overridden_defaults, f"Package defaults were overridden: {overridden_defaults}")
    evidence = {"disabled_from_start": True, "network_debug_lines": net_debug,
                "runtime_source_prefix": sources[0], "benchmark_default_overrides": overridden_defaults}
    if receiver:
        require(len(plain_ibd) == len(final_tip) == 1, "Missing ordinary IBD or pinned active-tip log marker")
        evidence.update(ibd_latch=plain_ibd[0], final_tip=final_tip[0])
    return evidence


def clock_pair():
    return {"utc_ns": time.time_ns(), "monotonic_ns": time.monotonic_ns()}


def await_isolated_rpc(m, receiver, sender, cap_seconds):
    deadline = min(receiver.started + cap_seconds, time.perf_counter() + 30)
    while (remaining := deadline - time.perf_counter()) > 0:
        require(receiver.proc.poll() is None and sender.proc.poll() is None, "Owned node exited during isolated readiness")
        try:
            state = receiver.rpc("getblockchaininfo", timeout=min(1.0, remaining))
            peers = receiver.rpc("getpeerinfo", timeout=min(1.0, max(.001, deadline-time.perf_counter())))
        except (OSError, http.client.HTTPException, m.RpcError):
            time.sleep(.025)
            continue
        require(state["chain"] == "regtest" and state["blocks"] == state["headers"] == 0 and
                state["initialblockdownload"] is True and peers == [], "Receiver advanced or connected before recording gate")
        return {"status": "ready-isolated", "peer_count": 0, "blocks": 0, "headers": 0, **clock_pair()}
    raise TimeoutError("Isolated receiver RPC readiness timeout")


def release_owned_peer(receiver, sender, acknowledgement):
    require(isinstance(acknowledgement, dict) and acknowledgement.get("status") == "recording-start-delivery-received",
            "No qualified recording delivery; peer remains disconnected")
    require(receiver.proc.poll() is None and sender.proc.poll() is None, "Owned peer process exited before release")
    require(receiver.rpc("getpeerinfo", timeout=.5) == [], "Unexpected peer before explicit release")
    before = clock_pair()
    elapsed = (before["monotonic_ns"] - acknowledgement["received_monotonic_ns"]) / 1e9
    require(0 <= elapsed <= 1, "Acknowledgement-to-peer-request exceeded fixed one-second cap; no release")
    # Exactly one manual loopback connection. No persistent addnode list or retry.
    value = receiver.rpc("addnode", "127.0.0.1:" + str(sender.p2p_port), "onetry", timeout=max(.001, 1-elapsed))
    after = clock_pair()
    require(value is None, "Unexpected onetry RPC response")
    require(after["monotonic_ns"] - acknowledgement["received_monotonic_ns"] <= 1000000000,
            "Acknowledgement-to-peer-RPC-completion exceeded fixed one-second cap")
    return {"status": "one-onetry-requested", "attempts": 1, "ack_to_request_seconds": elapsed,
            "request": before, "response": after, "loopback_only": True}


def run_case(m, resources, profiler, sender_exe, receiver_exe, fixture, info, directory, gui_args, cap_seconds,
             runtime_source, sender_runtime_source=None, thread_probe=None):
    directory.mkdir()
    result = {"status": "failed", "timing": {"early_peer_rpc_calls": 0}, "process_resources": {}, "cleanup": {}}
    counters = result["process_resources"]
    sender = receiver = profile_session = thread_observer = None
    profile_finished = False
    message_probe_errors = []

    def observe_message_phase(method, anchor):
        if thread_observer is not None:
            try:
                getattr(thread_observer, method)(anchor)
            except Exception as exc:
                message_probe_errors.append(method + ": " + type(exc).__name__ + ": " + str(exc))

    def message_cpu_result():
        try:
            if thread_observer is None:
                raise RuntimeError("No owned message-thread observer")
            cpu = thread_observer.result()
            if not isinstance(cpu, dict):
                raise TypeError("Message-thread observer did not return a mapping")
            if message_probe_errors:
                cpu = {**cpu, "status": "unqualified", "observer_errors": message_probe_errors}
            json.dumps(cpu)
            return cpu
        except Exception as exc:
            return {"status": "unqualified", "user_cpu_seconds": None, "user_cpu_interval_seconds": None,
                    "whole_process_cpu_fallback": False, "errors": message_probe_errors + [type(exc).__name__ + ": " + str(exc)]}

    def start_profile():
        if profile_session is not None:
            profile_session.body_started()

    def finish_profile():
        nonlocal profile_finished
        if profile_session is not None and not profile_finished:
            profile_finished = True
            result["profile"] = profile_session.finish(timeout=30)

    try:
        sender = normal_node(m, sender_exe, directory / "sender", info, fixture=fixture)
        sender.start()
        prep = m.await_tip(sender, 300, info)
        sender.verify_process()
        result["sender_preparation"] = {
            "seconds": prep["startup_to_ibd_clear_seconds"], "tip_proof": m.tip_proof(sender, info),
            "utxo": m.utxo(sender, info),
        }
        receiver = normal_node(m, receiver_exe, directory / "receiver", info, peer_port=sender.p2p_port,
                               gui_args=gui_args)
        receiver.fixture_tip = info["tip"]
        if profiler is not None:
            prepare = getattr(profiler, "prepare", None) or profiler.Profile
            profile_session = prepare(directory / "profile-evidence", sender.proc)
        counters["sender_before_receiver_launch"] = sample(resources, sender)
        result["timing"]["launch_utc_ns"] = time.time_ns()
        receiver.start()
        counters["receiver_immediately_after_launch"] = sample(resources, receiver)
        result["diagnostic_peer_gate"] = {"rpc_ready": await_isolated_rpc(m, receiver, sender, cap_seconds)}
        require(profile_session is not None, "Diagnostic overlay requires the owned profiler")
        result["diagnostic_peer_gate"]["attach_called"] = clock_pair()
        acknowledgement = profile_session.attach(receiver.proc)
        result["diagnostic_peer_gate"]["acknowledgement"] = acknowledgement
        result["diagnostic_peer_gate"]["peer_release"] = release_owned_peer(receiver, sender, acknowledgement)
        if thread_probe is not None:
            try:
                thread_observer = thread_probe.Observer(receiver, directory)
            except Exception as exc:
                message_probe_errors.append("constructor: " + type(exc).__name__ + ": " + str(exc))
        await_tip(m, receiver, sender, info, cap_seconds, result["timing"], start_profile,
                  lambda anchor: observe_message_phase("first_rpc", anchor),
                  lambda anchor: observe_message_phase("endpoint", anchor))
        if thread_probe is not None:
            result["message_handler_user_cpu"] = message_cpu_result()
        result["diagnostic_peer_gate"]["endpoint"] = clock_pair()
        counters["receiver_at_rpc_endpoint"] = sample(resources, receiver)
        counters["sender_at_rpc_endpoint"] = sample(resources, sender)
        finish_profile()
        counters["receiver_since_birth"] = {key: counters["receiver_at_rpc_endpoint"][key] for key in COUNTERS}
        counters["receiver_after_launch_delta"] = delta(counters["receiver_immediately_after_launch"],
                                                       counters["receiver_at_rpc_endpoint"])
        counters["sender_during_receiver_delta"] = delta(counters["sender_before_receiver_launch"],
                                                       counters["sender_at_rpc_endpoint"])
        result["timing"]["final_peer"] = peer_observation(receiver, sender, 3.0)
        verify_two_passes(result["timing"]["presync"], result["timing"]["final_peer"])
        result["two_header_passes_verified"] = True
        receiver.verify_process()
        result["info_log"] = {"sender": info_log(sender, sender_runtime_source or runtime_source),
                              "receiver": info_log(receiver, runtime_source, receiver=True)}
        result["tip_proof"] = m.tip_proof(receiver, info)
        result["verifychain"] = m.verify_chain(receiver, cap_seconds)
        result["utxo"] = m.utxo(receiver, info)
        if profiler is not None:
            require(isinstance(result.get("profile"), dict) and result["profile"].get("status") == "passed",
                    "Profile case lacked a qualified scoped profiler receipt")
        result["status"] = "passed"
    except (RuntimeError, OSError, ValueError, KeyError, TypeError,
            subprocess.SubprocessError, http.client.HTTPException) as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        if thread_probe is not None and "message_handler_user_cpu" not in result:
            result["message_handler_user_cpu"] = message_cpu_result()
        try:
            finish_profile()
        except (RuntimeError, OSError, ValueError, TypeError, subprocess.SubprocessError) as exc:
            result["profile_finish_error"] = f"{type(exc).__name__}: {exc}"
            result["status"] = "failed"
        for name, node in (("receiver", receiver), ("sender", sender)):
            if node is not None:
                try:
                    close = node.close()
                except OSError as exc:
                    close = {"pid": node.proc.pid if node.proc else None,
                             "reaped": node.proc.poll() is not None if node.proc else False,
                             "errors": [f"{type(exc).__name__}: {exc}"]}
                    result["status"] = "failed"
                    result.setdefault("error", f"{name} could not finish shutdown receipt")
                else:
                    if not m.successful_close(close):
                        result["status"] = "failed"
                        result.setdefault("error", f"{name} did not complete controlled shutdown")
                result["cleanup"][name] = close
        write_json(directory / "result.json", result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for path in ("common", "resources", "sender", "receiver", "fixture", "fixture-info", "work-dir"):
        parser.add_argument(f"--{path}", required=True, type=Path)
    parser.add_argument("--profiler", type=Path)
    parser.add_argument("--message-probe", type=Path)
    parser.add_argument("--platform", choices=("linux", "windows", "macos"), required=True)
    parser.add_argument("--arch", choices=("x86_64", "arm64", "armhf", "ppc64", "riscv64"), required=True)
    parser.add_argument("--archive-sha256", required=True)
    parser.add_argument("--runtime-source", required=True)
    parser.add_argument("--sender-runtime-source", required=True)
    parser.add_argument("--runtime-label", required=True)
    parser.add_argument("--runtime-tree", required=True)
    parser.add_argument("--receiver-sha256", required=True)
    parser.add_argument("--sender-sha256", help="Default is the verified receiver SHA-256")
    parser.add_argument("--trials", type=int, choices=(1, 3),
                        help="Three fresh trials by default. Profile mode is always one separate case.")
    parser.add_argument("--gui", action="store_true")
    parser.add_argument("--gui-arg", action="append", default=[])
    parser.add_argument("--trial-seconds", type=int, default=300)
    parser.add_argument("--diagnostic-peer-gate", action="store_true", required=True)
    args = parser.parse_args()
    require(args.diagnostic_peer_gate and args.profiler is not None and args.gui and args.trials == 1,
            "This separate diagnostic overlay cannot run a comparison cohort")
    require(args.work_dir.is_absolute(), "Use an absolute new work directory")
    work = args.work_dir.resolve()
    work.mkdir()
    root = {"schema": 1, "status": "failed", "diagnostic": "explicit-peer-gated-owned-CPU-observation",
            "comparison_harness": False, "performance_acceptance": False,
            "profiled": args.profiler is not None, "platform": args.platform, "architecture": args.arch,
            "interface": "gui" if args.gui else "cli", "emulation": False,
            "os_release": platform.release(), "common_harness_sha256": COMMON_SHA, "cases": []}
    try:
        m = load_module(args.common, "regtest100k_common", COMMON_SHA)
        require(all(re.fullmatch(r"[0-9a-f]{40}", pin) for pin in (args.runtime_source, args.runtime_tree, args.sender_runtime_source)),
                "Invalid runtime package source or tree digest")
        root.update(release_tag=args.runtime_label, release_source=args.runtime_source, release_tree=args.runtime_tree,
                    fixture_generator_source=m.RELEASE_SOURCE, fixture_generator_tree=m.RELEASE_TREE,
                    setting_policy={"dbcache": "release-default", "par": "release-default",
                                    "parpow": "release-default", "blocksxor": "release-default",
                                    "checkblockindex": 0, "debug": 0, "assumevalid": 0,
                                    "minimumchainwork": m.FIXTURE_WORK})
        resources = load_module(args.resources, "resource_metrics")
        require(callable(getattr(resources, "sample", None)), "Resource module must export sample(pid)")
        profiler = load_module(args.profiler, "native_scoped_profiler") if args.profiler else None
        thread_probe = load_module(args.message_probe, "owned_message_thread_probe") if args.message_probe else None
        if profiler is not None:
            require(any(callable(getattr(profiler, name, None)) for name in ("prepare", "Profile")),
                    "Profiler module must export prepare or Profile")
        require(1 <= args.trial_seconds <= 300, "Trial limit must be between 1 and 300 seconds")
        require(re.fullmatch(r"[0-9a-f]{64}", args.archive_sha256), "Invalid archive digest")
        require(re.fullmatch(r"[0-9a-f]{64}", args.receiver_sha256), "Invalid receiver executable digest")
        sender_pin = args.sender_sha256 or args.receiver_sha256
        require(re.fullmatch(r"[0-9a-f]{64}", sender_pin), "Invalid sender executable digest")
        require(profiler is None or args.trials != 3, "Profile mode runs one separate case")
        trials = args.trials or (1 if profiler is not None else 3)
        require(args.gui or not args.gui_arg, "GUI arguments require --gui")
        fixture = args.fixture.resolve(strict=True)
        info = m.fixture_metadata(args.fixture_info.resolve(strict=True), fixture)
        root["fixture"] = info
        root["machine"] = m.native_environment(args.platform, args.arch)
        sender_exe = args.sender.resolve(strict=True)
        receiver_exe = args.receiver.resolve(strict=True)
        for binary in (sender_exe, receiver_exe):
            m.verify_binary(binary, args.platform, args.arch)
        receiver_sha = m.sha256_file(receiver_exe)
        require(receiver_sha == args.receiver_sha256, "Receiver executable SHA-256 mismatch")
        sender_sha = m.sha256_file(sender_exe)
        require(sender_sha == sender_pin, "Sender executable SHA-256 mismatch")
        root.update(archive_sha256=args.archive_sha256, receiver_sha256=receiver_sha,
                    sender_sha256=sender_sha, trial_deadline_seconds=args.trial_seconds, trials=trials)
        gui_args = m.gui_arguments(args.gui_arg) if args.gui else None
        names = ("profile",) if profiler is not None else tuple(f"trial-{i:02}" for i in range(1, trials + 1))
        for name in names:
            case = run_case(m, resources, profiler, sender_exe, receiver_exe, fixture, info,
                            work / name, gui_args, args.trial_seconds, args.runtime_source, args.sender_runtime_source, thread_probe)
            root["cases"].append({"case": name, **case})
            write_json(work / "result.json", root)
            require(all(c["pid"] is None or c["reaped"] for c in case["cleanup"].values()),
                    "An owned child could not be reaped. Remaining cases were not launched.")
        require(all(case["status"] == "passed" for case in root["cases"]), "One or more fixed cases failed")
        if profiler is None:
            from statistics import median
            root["median_startup_to_ibd_clear_seconds"] = median(
                case["timing"]["endpoint"]["startup_to_ibd_clear_seconds"] for case in root["cases"])
        root["status"] = "passed"
    except (RuntimeError, OSError, ValueError, KeyError, TypeError, ImportError,
            subprocess.SubprocessError, http.client.HTTPException) as exc:
        root["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        write_json(work / "result.json", root)
    print(f"{root['status']} {work / 'result.json'}")
    return int(root["status"] != "passed")


if __name__ == "__main__":
    sys.exit(main())
