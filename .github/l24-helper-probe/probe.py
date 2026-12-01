"""Only four fixed known-nonsecret helper capability checks; no product or profiler."""
from pathlib import Path
import hashlib,json,os,platform,re,stat,subprocess,sys
os.umask(0o077)
HERE=Path(__file__).resolve().parent
RECIPIENT_SHA='07dec006bd452ba486efd0ebd575329a17af101ef8d4ca22703f73af9bef6b47'
PREFIX='L24_NONSECRET_HELPER_JSON='
FIXED_INPUT=b'L24 fixed known nonsecret CMS helper capability probe\n'
def require(value,reason):
    if not value:raise RuntimeError(reason)
def digest(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()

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

def safe_text(value,limit=512):
    text=str(value)
    text=re.sub(r'[\x00-\x08\x0b-\x1f\x7f]', ' ', text)
    if re.search(r'(?i)(?:GITHUB|GH_TOKEN|SSH_|AUTH_TOKEN|PASSWORD|PRIVATE.KEY|os\.environ|environment dump|Python path configuration|PYTHONHOME|PYTHONPATH)',text) or re.search(r'(?m)^\s*[A-Z_][A-Z0-9_]{2,}\s*=',text):
        return '[unsafe diagnostic detail suppressed]'
    text=re.sub(r'\[[^\]\n]*(?:/usr/|/Library/|openssl|python)[^\]\n]*\]', '[argument list omitted]', text)
    text=re.sub(r'(?:/[^\s\]\[\'"<>;,]+)+', '<path>', text)
    return text.encode('utf-8','replace')[:limit].decode('utf-8','ignore')

def safe_exception(exc):
    if isinstance(exc,subprocess.TimeoutExpired):return 'Fixed nonsecret command deadline exceeded'
    if isinstance(exc,subprocess.CalledProcessError):return 'Fixed nonsecret command return code '+str(exc.returncode)
    return safe_text(str(exc))

def private_work():
    os.umask(0o077)
    parent=Path(os.environ.get('RUNNER_TEMP',''))
    require(parent.is_absolute() and parent.is_dir() and not parent.is_symlink() and parent.stat().st_uid==os.getuid(),'Owned runner directory required')
    work=parent/'intel-L24-helper-capability'
    require(not work.exists() and not work.is_symlink(),'Fresh owned probe directory required')
    work.mkdir(mode=0o700)
    return work

def known_output(path):
    if not path.exists():return None
    require(path.is_file() and not path.is_symlink() and path.stat().st_uid==os.getuid(),'Only owned known output file')
    with path.open('rb') as stream:data=stream.read(512)
    return {'bytes':path.stat().st_size,'text':safe_text(data.decode('utf-8','replace')),'truncated':path.stat().st_size>512}

def run_case(work,name,argv,wrapped,controlled_output=None):
    folder=work/name;folder.mkdir(mode=0o700);(folder/'tmp').mkdir(mode=0o700)
    row={'name':name,'state':'before-fixed-call'}
    try:
        if wrapped:
            result=private_command(argv,folder,name,timeout=10,controlled_output=controlled_output)
            row.update(state='helper-returned',exit_code=result['exit_code'])
        else:
            done=subprocess.run(argv,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                                env=runtime_environment(folder),timeout=10)
            row.update(state='direct-returned',exit_code=done.returncode)
            row['stdout']={'bytes':len(done.stdout),'text':safe_text(done.stdout[:512].decode('utf-8','replace')),'truncated':len(done.stdout)>512}
            row['stderr']={'bytes':len(done.stderr),'text':safe_text(done.stderr[:512].decode('utf-8','replace')),'truncated':len(done.stderr)>512}
    except BaseException as exc:
        row.update(state='fixed-call-raised',exception_type=type(exc).__name__,error=safe_exception(exc))
    if wrapped:
        for stream in ['stdout','stderr']:
            value=known_output(folder/(name+'.'+stream))
            if value is not None:row[stream]=value
    if controlled_output is not None and controlled_output.exists():
        require(controlled_output.is_file() and not controlled_output.is_symlink(),'Known CMS output must be regular')
        row['nonsecret_cipher_bytes']=controlled_output.stat().st_size
    return row

def compact_summary(summary):
    # All fields already describe fixed nonsecret commands. Never expose argv or environment.
    while True:
        encoded=json.dumps(summary,ensure_ascii=True,separators=(',',':'))
        if len((PREFIX+encoded+'\n').encode())<=4096:return encoded
        largest=None
        for row in summary.get('cases',[]):
            candidates=[(row,'error')]+[(row[stream],'text') for stream in ['stdout','stderr'] if stream in row]
            for obj,key in candidates:
                if isinstance(obj.get(key),str) and len(obj[key])>16 and (largest is None or len(obj[key])>len(largest[0][largest[1]])):largest=(obj,key)
        require(largest is not None,'Safe summary overhead exceeds fixed cap')
        obj,key=largest;obj[key]=obj[key][:max(16,len(obj[key])//2)];summary['summary_text_truncated']=True

def main():
    summary={'schema':1,'diagnostic':'fixed-NONSECRET-helper-capability-only','workflow_head':os.environ.get('GITHUB_SHA'),
             'product_cases':0,'profiles':0,'models':0,'python_version':safe_text(sys.version,128),'machine':safe_text(platform.machine(),32),'cases':[]}
    try:
        require(platform.system()=='Darwin' and platform.machine()=='x86_64','Native standard Intel Mac required')
        require(digest(HERE/'public-recipient.pem')==RECIPIENT_SHA,'Public recipient certificate differs')
        work=private_work()
        summary['cases'].append(run_case(work,'direct-true',['/usr/bin/true'],False))
        summary['cases'].append(run_case(work,'wrapped-true',['/usr/bin/true'],True))
        summary['cases'].append(run_case(work,'wrapped-python',[sys.executable,'-B','-c','print("nonsecret-probe")'],True))
        fixed=work/'fixed-nonsecret-input.txt';fixed.write_bytes(FIXED_INPUT);cipher=work/'wrapped-cms'/'fixed-nonsecret-output.cms'
        summary['cases'].append(run_case(work,'wrapped-cms',['/usr/bin/openssl','cms','-encrypt','-binary','-aes-256-cbc','-outform','DER','-in',str(fixed),'-out',str(cipher),'-recip',str(HERE/'public-recipient.pem'),'-keyopt','rsa_padding_mode:oaep','-keyopt','rsa_oaep_md:sha256','-keyopt','rsa_mgf1_md:sha256'],True,controlled_output=cipher))
        summary['status']='all-fixed-cases-passed' if all(x.get('exit_code')==0 for x in summary['cases']) else 'fixed-case-failure-observed'
    except BaseException as exc:summary.update(status='safe-preflight-failure',exception_type=type(exc).__name__,error=safe_exception(exc))
    print(PREFIX+compact_summary(summary))
    return 0 if summary['status']=='all-fixed-cases-passed' else 1
if __name__=='__main__':raise SystemExit(main())
