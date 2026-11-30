"""One PID-attached Time Profiler capture; CPU schema/weights require later observed-data review."""
import gzip,hashlib,importlib.util,io,json,os,platform,re,selectors,signal,stat,subprocess,tarfile,threading,time
from pathlib import Path
import xml.etree.ElementTree as ET
spec=importlib.util.spec_from_file_location('owned_macos_resources',Path(__file__).parent/'frozen/resource_macos.py');resources=importlib.util.module_from_spec(spec);spec.loader.exec_module(resources)
BUNDLE_CAP=128*1024*1024;BUNDLE_ENTRY_CAP=4096;XML_CAP=32*1024*1024;TOC_CAP=512*1024;CONSOLE_CAP=64*1024

def require(value,reason):
    if not value:raise RuntimeError(reason)

def record_command(pid,sender,output):
    require(type(pid) is int and pid>1 and type(sender) is int and sender>1 and pid!=sender,'Only the independent owned receiver PID is admitted')
    return ['/usr/bin/xcrun','xctrace','record','--template','Time Profiler','--attach',str(pid),'--time-limit','5s','--output',str(output),'--no-prompt']

def bundle_inventory(root):
    root=Path(root);total=0;items=[];entries=0
    if not os.path.lexists(root):return items,total
    root_info=root.lstat()
    root_reparse=getattr(root_info,'st_file_attributes',0)&getattr(stat,'FILE_ATTRIBUTE_REPARSE_POINT',0)
    require(stat.S_ISDIR(root_info.st_mode) and not root.is_symlink() and not root_reparse,'Owned trace must be a real directory')
    pending=[root]
    while pending:
        directory=pending.pop()
        directory_info=directory.lstat()
        directory_reparse=getattr(directory_info,'st_file_attributes',0)&getattr(stat,'FILE_ATTRIBUTE_REPARSE_POINT',0)
        require(stat.S_ISDIR(directory_info.st_mode) and not directory.is_symlink() and not directory_reparse,'Unsafe trace bundle directory')
        with os.scandir(directory) as iterator:
            for entry in iterator:
                entries+=1
                require(entries<=BUNDLE_ENTRY_CAP,'Trace bundle exceeded fixed entry cap')
                info=entry.stat(follow_symlinks=False);mode=info.st_mode
                reparse=getattr(info,'st_file_attributes',0)&getattr(stat,'FILE_ATTRIBUTE_REPARSE_POINT',0)
                require(not entry.is_symlink() and not reparse and (stat.S_ISDIR(mode) or stat.S_ISREG(mode)),'Unsafe trace bundle entry')
                path=Path(entry.path)
                if stat.S_ISDIR(mode):
                    pending.append(path)
                else:
                    require(info.st_nlink==1,'Trace hardlink forbidden')
                    total+=info.st_size
                    require(total<=BUNDLE_CAP,'Trace bundle exceeded fixed byte cap')
                    items.append((path,info.st_size))
    return sorted(items,key=lambda item:str(item[0])),total


class Profile:
    def __init__(self,directory,sender_proc):
        require(platform.system()=='Darwin' and platform.machine()=='x86_64','Native Intel macOS required')
        self.directory=Path(directory);self.directory.mkdir(mode=0o700);self.sender=sender_proc.pid;self.receiver=None;self.child=None;self.worker=None
        self.bundle=self.directory/'receiver.trace';self.identities=[];self.endpoints=[];self.errors=[];self.commands=[];self.records={};self.finished=False;self.monitor_checks=0;self.hook=None;self.stop_requests=[]
    def identity(self,phase,record=True):
        require(self.receiver and self.receiver.poll() is None and self.receiver.pid!=self.sender,'Owned receiver exited or sender selected')
        value=resources.sample(self.receiver.pid);birth=value['process_start_abstime'];require(value['pid']==self.receiver.pid and type(birth) is int and birth>0,'Missing native process birth')
        if self.identities:require(birth==self.identities[0]['process_start_abstime'],'Receiver PID reused')
        row={k:value[k] for k in ['pid','process_start_abstime','sampled_monotonic_ns','source']};row['phase']=phase
        if record:self.identities.append(row);self.endpoints.append({'phase':phase,'sample':value})
        return row
    def attach(self,receiver_proc):self.receiver=receiver_proc;self.identity('attached-owned-child')
    def stop_child(self,reason):
        if self.child and self.child.poll() is None:
            self.stop_requests.append({'reason':reason,'owned_tracer_child_pid':self.child.pid})
            # Only our own process, without sudo/system-wide/name-based termination.
            self.child.terminate()
    def capture(self,argv,label,cap,timeout,monitor_bundle=False):
        out=self.directory/(label+'.stdout');err=self.directory/(label+'.stderr');require(not out.exists() and not err.exists(),'Preserve capture outputs')
        self.commands.append(argv);self.child=subprocess.Popen(argv,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE,bufsize=0)
        sel=selectors.DefaultSelector();counts={'stdout':0,'stderr':0};limits={'stdout':cap,'stderr':CONSOLE_CAP};streams={'stdout':out.open('xb'),'stderr':err.open('xb')};deadline=time.monotonic()+timeout;last=0
        try:
            for name,pipe in [('stdout',self.child.stdout),('stderr',self.child.stderr)]:os.set_blocking(pipe.fileno(),False);sel.register(pipe,selectors.EVENT_READ,name)
            while sel.get_map():
                now=time.monotonic()
                if now-last>=.1 and self.child.poll() is None:
                    self.identity('ownership-monitor',False);self.monitor_checks+=1
                    if monitor_bundle:bundle_inventory(self.bundle)
                    last=now
                require(now<=deadline,'Profiler command timeout; no retry')
                for key,_ in sel.select(.05):
                    try:data=os.read(key.fileobj.fileno(),65536)
                    except BlockingIOError:continue
                    if not data:sel.unregister(key.fileobj);key.fileobj.close();continue
                    old=counts[key.data];counts[key.data]+=len(data);streams[key.data].write(data[:max(0,limits[key.data]-old)])
                    require(counts[key.data]<=limits[key.data],'Fixed stream cap reached; no retry')
            code=self.child.wait(timeout=2)
        except Exception:
            self.stop_child('ownership/cap/timeout guard');raise
        finally:
            sel.close()
            for stream in streams.values():stream.close()
            for pipe in [self.child.stdout,self.child.stderr]:
                if not pipe.closed:pipe.close()
        value={'argv':argv,'exit_code':code,'stdout':str(out),'stderr':str(err),'stdout_bytes':out.stat().st_size,'stderr_bytes':err.stat().st_size,'stdout_sha256':hashlib.sha256(out.read_bytes()).hexdigest(),'stderr_sha256':hashlib.sha256(err.read_bytes()).hexdigest()};self.records[label]=value
        require(code==0,'Native profiler command failed; no permission/configuration changes or fallback')
        return out
    def record(self):
        try:self.capture(record_command(self.receiver.pid,self.sender,self.bundle),'record',CONSOLE_CAP,25,True)
        except Exception as exc:self.errors.append(type(exc).__name__+': '+str(exc))
        self.record_finished_utc_ns=time.time_ns()
    def body_started(self):
        require(self.worker is None,'One profiling window only');self.hook=time.time_ns();self.identity('full-headers-before-profiler')
        require(Path('/usr/bin/xcrun').is_file(),'xcrun unavailable; no fallback')
        self.worker=threading.Thread(target=self.record,name='owned-time-profiler',daemon=True);self.worker.start()
    def finish(self,timeout=30):
        require(not self.finished,'Only one finish');self.finished=True
        receipt={'status':'failed','tool':'xctrace Time Profiler','seconds':5,'diagnostic_only':True,'scored':False,'target_pid':self.receiver.pid if self.receiver else None,'hook_utc_ns':self.hook,'CPU_interpretation':'PENDING observed-schema review; no percentages/gains/model','trace_bundle_path':str(self.bundle),'scope':'Exact numeric PID attach, no all-processes/launch/child-follow/sudo/fallback'}
        try:
            require(self.worker is not None,'Full-header hook not reached');self.worker.join(timeout=min(timeout,28));require(not self.worker.is_alive(),'Profiler did not finish')
            require(not self.errors,'Profiler failed: '+'; '.join(self.errors));items,total=bundle_inventory(self.bundle);require(items and total>0,'Empty owned trace')
            toc=self.capture(['/usr/bin/xcrun','xctrace','export','--input',str(self.bundle),'--toc'],'toc',TOC_CAP,30)
            table=self.capture(['/usr/bin/xcrun','xctrace','export','--input',str(self.bundle),'--xpath','/trace-toc/run[@number="1"]/data/table[@schema="time-profile"]'],'time-profile',XML_CAP,30)
            items,total=bundle_inventory(self.bundle);require(items and total>0,'Empty owned trace after export')
            self.records['bundle']={'bytes':total,'files':[{'name':str(p.relative_to(self.bundle)),'bytes':size,'sha256':hashlib.sha256(p.read_bytes()).hexdigest()} for p,size in items]}
            self.identity('profiler-finished-before-receiver-stop')
            receipt.update(status='passed',CPU_schema_status='private-unreviewed-no-CPU-percentage-claim',toc_path=str(toc),cpu_xml_path=str(table),bundle_bytes=total,bundle_file_count=len(items),actual_recording_overlap='UNKNOWN until actual TOC/sample timestamps reviewed; CLI launch is not recording start')
        except Exception as exc:
            receipt['error']=type(exc).__name__+': '+str(exc)
            # All partial data and shape metadata stay private until encrypted; no public raw fallback.
            shapes={}
            for label in ['toc','time-profile']:
                path=self.directory/(label+'.stdout')
                if path.is_file():
                    raw=path.read_bytes();item={'bytes':len(raw),'sha256':hashlib.sha256(raw).hexdigest()}
                    if not re.search(br'<!\s*(?:DOCTYPE|ENTITY)',raw,re.I):
                        try:
                            root=ET.fromstring(raw);item['root']=root.tag;item['tag_counts']=dict(__import__('collections').Counter(n.tag for n in root.iter()));item['attribute_names']=sorted({k for n in root.iter() for k in n.attrib})
                        except ET.ParseError:item['XML_parse_failed']=True
                    shapes[label]=item
            receipt['unvalidated_structural_shapes_only']=shapes
        receipt.update(identity_checks=self.identities,resource_endpoints=self.endpoints,monitor_checks=self.monitor_checks,commands=self.commands,command_receipts=self.records,errors=self.errors,stop_requests=self.stop_requests,finished_utc_ns=time.time_ns(),record_finished_utc_ns=getattr(self,'record_finished_utc_ns',None))
        (self.directory/'time-profiler-receipt.json').write_text(json.dumps(receipt,indent=2)+'\n');return receipt

def prepare(directory,sender_proc):return Profile(directory,sender_proc)
