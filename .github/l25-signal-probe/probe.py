from pathlib import Path
import hashlib,json,os,platform,re,selectors,signal,subprocess,sys,time
os.umask(0o077)
HERE=Path(__file__).resolve().parent
PREFIX='L25_NONSECRET_SIGNAL_JSON='
def require(v,m):
    if not v:raise ValueError(m)
def digest(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()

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
    def stop_owned_group(child):
        nonlocal stopped
        if stopped:
            return
        # Never poll/wait/reap this session leader before BOTH signals.
        # A zombie leader still reserves its PID, preventing PGID reuse.
        try:
            os.killpg(child.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        time.sleep(0.1)
        try:
            os.killpg(child.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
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

def private_work():
    parent=Path(os.environ.get('RUNNER_TEMP',''))
    require(parent.is_absolute() and parent.is_dir() and not parent.is_symlink() and parent.stat().st_uid==os.getuid(),'Owned runner directory required')
    work=parent/'intel-L25-signal-operation';require(not work.exists() and not work.is_symlink(),'Fresh owned probe work required');work.mkdir(mode=0o700);(work/'tmp').mkdir(mode=0o700)
    return work

def parse_group(data,pgid):
    result={'ownGroupCount':0,'live_nonZ_count':0,'leader_state':None,'otherUIDlivecount':0,'unknown_parse':False}
    for raw in data.splitlines():
        fields=raw.split()
        if len(fields)!=4 or not all(x.isdigit() for x in fields[:3]) or re.fullmatch(rb'[A-Za-z+<>0-9?_-]{1,16}',fields[3]) is None:
            result['unknown_parse']=True;continue
        pid,group,uid=map(int,fields[:3]);state=fields[3].decode('ascii')
        if group!=pgid:continue
        result['ownGroupCount']+=1
        live=not state.startswith('Z');result['live_nonZ_count']+=int(live)
        result['otherUIDlivecount']+=int(live and uid!=os.getuid())
        if pid==pgid:result['leader_state']=state
    return result

def group_snapshot(pgid,work):
    result={'ps_exit_code':None,'ps_timed_out':False,'ps_output_over_cap':False,'unknown_parse':True}
    child=None;sel=None;data=bytearray()
    try:
        child=subprocess.Popen(['/bin/ps','-A','-o','pid=,pgid=,uid=,stat='],stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,env=runtime_environment(work))
        sel=selectors.DefaultSelector();sel.register(child.stdout,selectors.EVENT_READ);deadline=time.monotonic()+3
        while sel.get_map():
            remaining=deadline-time.monotonic()
            if remaining<=0:result['ps_timed_out']=True;break
            for key,_ in sel.select(remaining):
                part=os.read(key.fd,min(4096,65537-len(data)))
                if not part:sel.unregister(key.fileobj);continue
                data.extend(part)
                if len(data)>65536:result['ps_output_over_cap']=True;break
            if result['ps_output_over_cap']:break
        if result['ps_timed_out'] or result['ps_output_over_cap']:
            child.kill();child.wait(timeout=1)
        else:
            result['ps_exit_code']=child.wait(timeout=max(.001,deadline-time.monotonic()))
            if result['ps_exit_code']==0:result.update(parse_group(bytes(data),pgid))
    except BaseException as exc:
        result['ps_error_type']=type(exc).__name__
        if child is not None and child.poll() is None:
            try:child.kill();child.wait(timeout=1)
            except BaseException:pass
    finally:
        if sel is not None:sel.close()
        if child is not None and child.stdout is not None:child.stdout.close()
    return result

def origins(exc):
    out=[];seen=set()
    while exc is not None and id(exc) not in seen and len(out)<4:
        seen.add(id(exc));frames=[];tb=exc.__traceback__
        while tb is not None:
            frames.append({'function':re.sub('[^A-Za-z0-9_<>]','?',tb.tb_frame.f_code.co_name)[:64],'line':tb.tb_lineno});tb=tb.tb_next
        out.append({'exception_type':type(exc).__name__,'errno':getattr(exc,'errno',None),'frames':frames[-6:]})
        exc=exc.__cause__ if exc.__cause__ is not None else exc.__context__
    return out

def main():
    result={'schema':1,'diagnostic':'fixed-NONSECRET-signal-operation-only','workflow_head':os.environ.get('GITHUB_SHA'),'product_cases':0,'profiles':0,'crypto_calls':0,'models':0,'signal_events':[]}
    original=os.killpg
    try:
        require(platform.system()=='Darwin' and platform.machine()=='x86_64','Native Intel Mac required')
        work=private_work()
        def record_signal(pgid,sig):
            row={'signal_number':int(sig),'signal_name':signal.Signals(sig).name,'before_call':group_snapshot(pgid,work)};result['signal_events'].append(row)
            try:
                value=original(pgid,sig);row['success']=True;return value
            except BaseException as exc:
                row.update(success=False,exception_type=type(exc).__name__,errno=getattr(exc,'errno',None));raise
        os.killpg=record_signal
        result['state']='before-wrapped-true'
        try:
            value=private_command(['/usr/bin/true'],work,'wrapped-true',timeout=10)
            result.update(state='helper-returned',exit_code=value['exit_code'])
        except BaseException as exc:result.update(state='helper-raised',exception_origins=origins(exc))
    except BaseException as exc:result.update(state='probe-preflight-raised',exception_origins=origins(exc))
    finally:os.killpg=original
    result['killpg_restored']=os.killpg is original
    result['status']='fixed-case-passed' if result.get('exit_code')==0 else 'fixed-case-failure-observed'
    encoded=json.dumps(result,separators=(',',':'));require(len((PREFIX+encoded+'\n').encode())<=4096,'Bounded public summary required')
    print(PREFIX+encoded);return 0 if result['status']=='fixed-case-passed' else 1
if __name__=='__main__':raise SystemExit(main())
