"""Qualified private-command V3 and actual-HOME environment; unchanged function bodies."""
import os,sys,subprocess,hashlib
from pathlib import Path

def require(condition, message):
    if not condition:
        raise RuntimeError(message)

def digest(path):
    hasher = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()

def runtime_environment(work, isolated=None):
    inherited_user_directory = os.environ.get('HOME')
    require(isinstance(inherited_user_directory, str) and Path(inherited_user_directory).is_absolute(), 'Existing absolute HOME required')
    private_config_dir = isolated or work / 'transport-config'
    private_config_dir.mkdir(mode=0o700, exist_ok=True)
    require(private_config_dir.is_dir() and not private_config_dir.is_symlink() and
            private_config_dir.stat().st_uid == os.getuid() and private_config_dir.stat().st_mode & 0o077 == 0,
            'Owned private configuration directory required')
    return {'PATH': '/usr/bin:/bin:/usr/sbin:/sbin', 'LANG': 'en_US.UTF-8', 'LC_ALL': 'en_US.UTF-8',
            'TZ': 'UTC', 'TMPDIR': str(work / 'tmp'), 'HOME': inherited_user_directory, 'CFFIXED_USER_HOME': str(private_config_dir),
            'QT_QPA_PLATFORM': 'cocoa', 'PYTHONDONTWRITEBYTECODE': '1'}

def private_command(argv, work, name, file_limit=65536, *, controlled_output=None, timeout=60):
    import selectors, signal, stat, sys, time
    work = Path(work)
    out, err = work / (name + '.stdout'), work / (name + '.stderr')
    require(not os.path.lexists(out) and not os.path.lexists(err), 'Preserve private command output')
    require(type(file_limit) is int and 0 < file_limit <= 16 * 1024 * 1024, 'Invalid controlled file cap')
    require(isinstance(timeout, (int, float)) and 0 < timeout <= 60, 'Invalid private command deadline')
    artifact = Path(controlled_output) if controlled_output is not None else None
    if artifact is not None:
        require(artifact.parent.resolve() == work.resolve() and not os.path.lexists(artifact), 'Fresh controlled output in private work required')
    def check_artifact():
        if artifact is not None and os.path.lexists(artifact):
            info = artifact.lstat()
            require(stat.S_ISREG(info.st_mode) and not artifact.is_symlink() and info.st_nlink == 1 and info.st_size <= file_limit,
                    'Controlled private output exceeded its file/type cap')
    # Keep the new session leader alive until group cleanup. Its unreaped PID
    # pins the PGID even when the actual tool exits before descendants do.
    supervisor = """import os,subprocess,sys,traceback
fd=int(sys.argv[1])
try:
    command=subprocess.Popen(sys.argv[2:],stdin=subprocess.DEVNULL,close_fds=True)
    code=command.wait()
except BaseException:
    traceback.print_exc()
    code=127
os.write(fd,(str(code)+'\\n').encode('ascii'))
os.close(fd)
sys.stdin.buffer.read(1)
"""
    stopped = False
    cleanup_attempted = False
    def zombie_only_owned_group(child):
        # The caller has not polled/waited/reaped this private session leader.
        # A failed signal is tolerated only with complete independent evidence.
        import re
        if sys.platform != 'darwin' or child.returncode is not None:
            return False
        probe = None
        probe_selector = None
        data = bytearray()
        try:
            probe = subprocess.Popen(['/bin/ps', '-A', '-o', 'pid=,pgid=,uid=,stat='],
                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL, env=runtime_environment(work))
            probe_selector = selectors.DefaultSelector()
            probe_selector.register(probe.stdout, selectors.EVENT_READ)
            deadline = time.monotonic() + 3
            while probe_selector.get_map():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                for key, _ in probe_selector.select(remaining):
                    chunk = os.read(key.fd, min(4096, 65537 - len(data)))
                    if not chunk:
                        probe_selector.unregister(key.fileobj)
                        continue
                    data.extend(chunk)
                    if len(data) > 65536:
                        return False
            if probe.wait(timeout=max(.001, deadline - time.monotonic())) != 0:
                return False
            if not data.endswith(b'\n'):
                return False
            members = {}
            for line in data.splitlines():
                fields = line.split()
                if len(fields) != 4 or not all(x.isdigit() for x in fields[:3]) or re.fullmatch(rb'[A-Za-z+<>0-9?_-]{1,16}', fields[3]) is None:
                    return False
                pid, pgid, uid = map(int, fields[:3])
                if pgid != child.pid:
                    continue
                if pid in members or uid != os.getuid() or not fields[3].startswith(b'Z'):
                    return False
                members[pid] = fields[3]
            return child.pid in members and child.returncode is None
        except BaseException:
            return False
        finally:
            if probe_selector is not None:
                try:
                    probe_selector.close()
                except BaseException:
                    pass
            if probe is not None:
                if probe.poll() is None:
                    try:
                        probe.kill()
                        probe.wait(timeout=1)
                    except BaseException:
                        pass
                try:
                    probe.stdout.close()
                except BaseException:
                    pass
    def stop_owned_group(child):
        nonlocal stopped, cleanup_attempted
        if cleanup_attempted:
            return
        cleanup_attempted = True
        # Never poll/wait/reap this session leader before BOTH signals.
        # A zombie leader still reserves its PID, preventing PGID reuse.
        try:
            os.killpg(child.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        except PermissionError as exc:
            if exc.errno != 1 or not zombie_only_owned_group(child):
                raise
        time.sleep(0.1)
        try:
            os.killpg(child.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        except PermissionError as exc:
            if exc.errno != 1 or not zombie_only_owned_group(child):
                raise
        child.wait(timeout=2)
        stopped = True
    with out.open('xb') as stdout, err.open('xb') as stderr:
        status_read, status_write = os.pipe()
        try:
            child = subprocess.Popen([sys.executable, '-B', '-c', supervisor, str(status_write), *argv],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                     env=runtime_environment(work), pass_fds=(status_write,), bufsize=0, start_new_session=True)
        except BaseException:
            os.close(status_read)
            raise
        finally:
            os.close(status_write)
        counts = {'stdout': 0, 'stderr': 0}; streams = {'stdout': stdout, 'stderr': stderr}
        deadline = time.monotonic() + timeout
        selector = selectors.DefaultSelector(); status_data = b''; code = None
        try:
            for label, pipe in (('stdout', child.stdout), ('stderr', child.stderr), ('status', status_read)):
                fd = pipe if isinstance(pipe, int) else pipe.fileno()
                os.set_blocking(fd, False); selector.register(pipe, selectors.EVENT_READ, label)
            while selector.get_map():
                require(time.monotonic() <= deadline, 'Private command timeout')
                check_artifact()
                for key, mask in selector.select(timeout=0.05):
                    fd = key.fileobj if isinstance(key.fileobj, int) else key.fileobj.fileno()
                    try:
                        data = os.read(fd, 65536)
                    except BlockingIOError:
                        continue
                    if not data:
                        selector.unregister(key.fileobj)
                        if key.data == 'status':
                            require(code is not None, 'Private command status missing')
                        continue
                    if key.data == 'status':
                        require(code is None and len(status_data) + len(data) <= 32, 'Invalid private command status')
                        status_data += data
                        if status_data.endswith(b'\n'):
                            code = int(status_data[:-1])
                            require(str(code).encode('ascii') + b'\n' == status_data, 'Invalid private command status')
                            stop_owned_group(child)
                    else:
                        previous = counts[key.data]; counts[key.data] += len(data)
                        streams[key.data].write(data[:max(0, 65536 - previous)])
                        require(counts[key.data] <= 65536, 'Private command console cap exceeded')
            require(code is not None, 'Private command status missing')
            check_artifact()
            require(code == 0, 'Private native capability/encryption command failed')
        except BaseException:
            stop_owned_group(child)
            raise
        finally:
            if not stopped:
                stop_owned_group(child)
            selector.close(); os.close(status_read)
            child.stdin.close(); child.stdout.close(); child.stderr.close()
    return {'argv': argv, 'exit_code': code, 'stdout_sha256': digest(out), 'stderr_sha256': digest(err)}
