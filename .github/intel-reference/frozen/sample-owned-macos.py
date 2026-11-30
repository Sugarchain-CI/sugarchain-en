"""Separate unscored stack sampling for an explicitly owned native macOS receiver."""
import json
from pathlib import Path
import platform
import subprocess
import time

class Profile:
    def __init__(self, directory, sender_proc):
        if platform.system() != "Darwin" or platform.machine() != "x86_64":
            raise RuntimeError("Native Intel macOS required")
        self.directory = Path(directory)
        self.directory.mkdir()
        self.receiver = None
        self.child = None
        self.started = None
        self.output = self.directory / "receiver-sample.txt"
        self.console = None

    def attach(self, receiver_proc):
        if receiver_proc.poll() is not None:
            raise RuntimeError("Owned receiver has exited")
        self.receiver = receiver_proc

    def body_started(self):
        if self.child is not None:
            return
        if self.receiver is None or self.receiver.poll() is not None:
            raise RuntimeError("No live owned receiver to sample")
        self.console = (self.directory / "sample-console.log").open("wb")
        self.started = time.monotonic()
        self.child = subprocess.Popen(
            ["/usr/bin/sample", str(self.receiver.pid), "3", "1", "-file", str(self.output)],
            stdout=self.console, stderr=subprocess.STDOUT,
        )

    def finish(self, timeout=30):
        receipt = {"scored": False, "tool": "/usr/bin/sample", "seconds": 3,
                   "interval_ms": 1, "target_pid": self.receiver.pid if self.receiver else None,
                   "stack_path": str(self.output)}
        if self.child is None:
            receipt.update(status="failed", error="Activation sampling was never started")
        else:
            try:
                code = self.child.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                self.child.terminate()
                try:
                    self.child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    self.child.kill()
                    self.child.wait(timeout=5)
                receipt.update(status="failed", error="Owned sampler timed out")
            else:
                available = self.output.is_file() and self.output.stat().st_size > 0
                excerpt = ""
                if available:
                    text = self.output.read_text(errors="replace")
                    body = text.split("Call graph:", 1)[-1]
                    excerpt = "\n".join(body.splitlines()[:65])[:5000]
                receipt.update(status="passed" if code == 0 and available else "failed",
                               call_graph_excerpt=excerpt,
                               sampler_exit_code=code, sample_bytes=self.output.stat().st_size if available else 0,
                               collection_seconds=time.monotonic() - self.started,
                               interpretation="Sample availability does not prove a particular bottleneck")
            finally:
                self.console.close()
        (self.directory / "sample-receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")
        return receipt

def prepare(directory, sender_proc):
    return Profile(directory, sender_proc)
