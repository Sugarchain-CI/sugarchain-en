"""One PID-attached Time Profiler capture; CPU schema/weights require later observed-data review."""
import gzip,hashlib,importlib.util,io,json,os,platform,re,selectors,signal,stat,subprocess,tarfile,threading,time
from pathlib import Path
import xml.etree.ElementTree as ET
spec=importlib.util.spec_from_file_location('owned_macos_resources',Path(__file__).parent/'frozen/resource_macos.py');resources=importlib.util.module_from_spec(spec);spec.loader.exec_module(resources)
BUNDLE_CAP=128*1024*1024;BUNDLE_ENTRY_CAP=4096;XML_CAP=32*1024*1024;TOC_CAP=512*1024;CONSOLE_CAP=64*1024

def require(value,reason):
    if not value:raise RuntimeError(reason)

def record_command(pid,sender,output,notification):
    require(type(pid) is int and pid>1 and type(sender) is int and sender>1 and pid!=sender,'Only the independent owned receiver PID is admitted')
    require(re.fullmatch(r'org\.sugarchain\.diagnostic\.recording\.[0-9a-f]{48}',notification) is not None,'Fresh actual recording nonce required')
    return ['/usr/bin/xcrun','xctrace','record','--template','Time Profiler','--attach',str(pid),'--time-limit','5s','--output',str(output),'--no-prompt','--notify-tracing-started',notification]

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
        self.bundle=self.directory/'receiver.trace';self.identities=[];self.endpoints=[];self.errors=[];self.commands=[];self.records={};self.finished=False;self.monitor_checks=0;self.hook=None;self.stop_requests=[];self.recorder_observation={"status":"not-due","scheduled_after_seconds":8,"sample_seconds":1};self.observation_checked=False
        self.record_stopped=threading.Event();self.abort_record=threading.Event();self.recorder_identity_ready=threading.Event();self.recorder_identity=None;self.start_delivery=None;self.acknowledgement=None;self.phase_clocks={}
    def identity(self,phase,record=True):
        require(self.receiver and self.receiver.poll() is None and self.receiver.pid!=self.sender,'Owned receiver exited or sender selected')
        value=resources.sample(self.receiver.pid);birth=value['process_start_abstime'];require(value['pid']==self.receiver.pid and type(birth) is int and birth>0,'Missing native process birth')
        if self.identities:require(birth==self.identities[0]['process_start_abstime'],'Receiver PID reused')
        row={k:value[k] for k in ['pid','process_start_abstime','sampled_monotonic_ns','source']};row['phase']=phase
        if record:self.identities.append(row);self.endpoints.append({'phase':phase,'sample':value})
        return row
    def attach(self,receiver_proc):
        require(threading.current_thread() is threading.main_thread(),'Main attach thread owns notification FD')
        require(self.worker is None,'Only one recording attach')
        self.receiver=receiver_proc;self.identity('attached-owned-child')
        self.phase_clocks['attach']={'utc_ns':time.time_ns(),'monotonic_ns':time.monotonic_ns()}
        require(Path('/usr/bin/xcrun').is_file(),'xcrun unavailable; no fallback')
        module_spec=importlib.util.spec_from_file_location('diagnostic_notify_fd',Path(__file__).parent/'notify_start_fd.py')
        notify=importlib.util.module_from_spec(module_spec);module_spec.loader.exec_module(notify)
        delivery=notify.Delivery('recording');self.start_delivery=delivery.name
        receipt={'status':'failed','ack_deadline_seconds':114,'record_completion_watchdog_seconds':120,
                 'ack_to_peer_request_cap_seconds':1,'ack_is_not_a_timestamp_or_remaining_window_proof':True}
        try:
            delivery.assert_empty()
            self.worker=threading.Thread(target=self.record,name='owned-time-profiler',daemon=True);self.worker.start()
            def check_owned_recording():
                self.identity('ack-wait-ownership',False)
                require(not self.record_stopped.is_set(),'Recorder finished or failed before start delivery')
            value=delivery.wait(114,check_owned_recording)
            check_owned_recording()
            require(self.recorder_identity_ready.is_set() and self.recorder_identity is not None,'Owned recorder birth unavailable at acknowledgement')
            actual=resources.sample(self.recorder_identity['pid'])
            require(actual['pid']==self.recorder_identity['pid'] and actual['process_start_abstime']==self.recorder_identity['process_start_abstime'], 'Recorder PID/birth changed before acknowledgement')
            self.identity('recording-start-delivery')
            self.acknowledgement={**value,'status':'recording-start-delivery-received','recorder_identity':self.recorder_identity}
            receipt.update(self.acknowledgement)
        except BaseException as exc:
            self.abort_record.set();receipt['error']=type(exc).__name__+': '+str(exc);raise
        finally:
            try:delivery.close()
            except BaseException as exc:
                self.abort_record.set();receipt['status']='failed';receipt['cancel_error']=type(exc).__name__+': '+str(exc);raise
            finally:(self.directory/'recording-start-delivery.json').write_text(json.dumps(receipt,indent=2)+'\n')
        self.phase_clocks['ack']={'utc_ns':value['received_utc_ns'],'monotonic_ns':value['received_monotonic_ns']}
        return self.acknowledgement

    def stop_child(self,reason):
        if self.child and self.child.poll() is None:
            self.stop_requests.append({'reason':reason,'owned_tracer_child_pid':self.child.pid})
            # Only our own process, without sudo/system-wide/name-based termination.
            self.child.terminate()
    def observe_recorder(self,recorder,birth,record_deadline):
        # Only this capture thread may poll/wait the recorder. Hold its strong
        # Popen reference unreaped throughout sampler validation and cleanup.
        note={'status':'failed','scheduled_after_seconds':8,'sample_seconds':1,'sample_file_cap_bytes':2*1024*1024,'console_cap_bytes':16384,'pid_reaped_during_observation':False}
        self.recorder_observation=note
        sampler=None;sel=None;streams={};raw=self.directory/'recorder-8s-sample.raw';sealed=self.directory/'recorder-8s-sample.txt'
        started=time.monotonic();deadline=min(started+16,record_deadline-1)
        try:
            require(deadline-started>=1.5,'Insufficient original record deadline for observation')
            require(recorder is self.child and recorder.returncode is None and type(birth) is int and birth>0,'Pinned owned recorder required')
            before=resources.sample(recorder.pid);require(before['pid']==recorder.pid and before['process_start_abstime']==birth,'Recorder birth changed before observation')
            note['before']={k:before[k] for k in ['pid','process_start_abstime','sampled_monotonic_ns']}
            require(not raw.exists() and not raw.is_symlink() and not sealed.exists(),'Fresh owned sampler output required')
            argv=['/usr/bin/sample',str(recorder.pid),'1','1','-file',str(raw)]
            note['argv']=argv
            paths={name:self.directory/('recorder-sample.'+name) for name in ['stdout','stderr']}
            require(all(not q.exists() and not q.is_symlink() for q in paths.values()),'Preserve sampler streams')
            streams={name:q.open('xb') for name,q in paths.items()}
            sampler=subprocess.Popen(argv,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE,bufsize=0,close_fds=True)
            sel=selectors.DefaultSelector();counts={'stdout':0,'stderr':0}
            for name,pipe in [('stdout',sampler.stdout),('stderr',sampler.stderr)]:os.set_blocking(pipe.fileno(),False);sel.register(pipe,selectors.EVENT_READ,name)
            while sel.get_map():
                require(time.monotonic()<=deadline,'Owned recorder sampler deadline exceeded')
                if raw.exists():
                    info=raw.lstat();require(stat.S_ISREG(info.st_mode) and not raw.is_symlink() and info.st_nlink==1 and info.st_uid==os.getuid(),'Unsafe owned sampler output')
                    require(info.st_size<=2*1024*1024,'Owned recorder sample file cap exceeded')
                for key,_ in sel.select(min(.05,max(0,deadline-time.monotonic()))):
                    try:data=os.read(key.fileobj.fileno(),65536)
                    except BlockingIOError:continue
                    if not data:sel.unregister(key.fileobj);continue
                    prior=counts[key.data];counts[key.data]+=len(data);streams[key.data].write(data[:max(0,16384-prior)])
                    require(counts[key.data]<=16384,'Owned recorder sampler console cap exceeded')
            code=sampler.wait(timeout=max(.001,min(.25,deadline-time.monotonic())));note['exit_code']=code
            require(code==0,'Owned recorder sampler failed')
            after=resources.sample(recorder.pid);require(recorder is self.child and recorder.returncode is None and after['pid']==recorder.pid and after['process_start_abstime']==birth,'Recorder birth changed after observation')
            note['after']={k:after[k] for k in ['pid','process_start_abstime','sampled_monotonic_ns']}
            note['status']='observed-owned-recorder-private-only'
        except Exception as exc:
            note['error']=type(exc).__name__+': '+str(exc)
        finally:
            if sampler is not None:
                try:
                    if sampler.poll() is None:
                        sampler.terminate()
                        try:sampler.wait(timeout=.25)
                        except subprocess.TimeoutExpired:sampler.kill();sampler.wait(timeout=.25)
                except Exception as exc:note['cleanup_error']=type(exc).__name__+': '+str(exc)
            try:
                if sel is not None:sel.close()
                for stream in streams.values():stream.close()
                if sampler is not None:
                    for pipe in [sampler.stdout,sampler.stderr]:
                        if not pipe.closed:pipe.close()
            except Exception as exc:note['stream_cleanup_error']=type(exc).__name__+': '+str(exc)
            try:
                if raw.exists():
                    info=raw.lstat();require(stat.S_ISREG(info.st_mode) and not raw.is_symlink() and info.st_nlink==1 and info.st_uid==os.getuid(),'Unsafe final sampler output')
                    with raw.open('rb') as source,sealed.open('xb') as target:target.write(source.read(2*1024*1024))
                    note.update(raw_sample_bytes_observed=info.st_size,sealed_sample_bytes=sealed.stat().st_size,sample_truncated=info.st_size>2*1024*1024,sample_sha256=hashlib.sha256(sealed.read_bytes()).hexdigest())
                    if note['sample_truncated']:note['status']='failed-file-cap-private-prefix-only'
                elif note['status']=='observed-owned-recorder-private-only':note.update(status='failed',error='Owned sampler produced no output file')
            except Exception as exc:note.update(status='failed',file_error=type(exc).__name__+': '+str(exc))
            note['elapsed_seconds']=time.monotonic()-started

    def capture(self,argv,label,cap,timeout,monitor_bundle=False):
        out=self.directory/(label+'.stdout');err=self.directory/(label+'.stderr');require(not out.exists() and not err.exists(),'Preserve capture outputs')
        self.commands.append(argv);self.child=subprocess.Popen(argv,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE,bufsize=0)
        sel=selectors.DefaultSelector();counts={'stdout':0,'stderr':0};limits={'stdout':cap,'stderr':CONSOLE_CAP};streams={'stdout':out.open('xb'),'stderr':err.open('xb')};capture_started=time.monotonic();deadline=capture_started+timeout;last=0;recorder_birth=None
        try:
            if label=='record':
                try:
                    initial=resources.sample(self.child.pid);require(initial['pid']==self.child.pid and type(initial['process_start_abstime']) is int and initial['process_start_abstime']>0,'Missing owned recorder birth');recorder_birth=initial['process_start_abstime'];self.recorder_identity={k:initial[k] for k in ['pid','process_start_abstime','sampled_monotonic_ns','source']};self.recorder_identity_ready.set()
                except Exception as exc:self.recorder_observation['initial_identity_error']=type(exc).__name__+': '+str(exc)
            for name,pipe in [('stdout',self.child.stdout),('stderr',self.child.stderr)]:os.set_blocking(pipe.fileno(),False);sel.register(pipe,selectors.EVENT_READ,name)
            while sel.get_map():
                now=time.monotonic()
                if label=='record':require(not self.abort_record.is_set(),'Attach notification gate failed; stop owned recorder')
                if label=='record' and not self.observation_checked and now>=capture_started+8:
                    self.observation_checked=True
                    if self.child.poll() is None:self.observe_recorder(self.child,recorder_birth,deadline)
                    else:self.recorder_observation['status']='skipped-recorder-finished-before-observation'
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
            if label=='record' and not self.observation_checked:self.recorder_observation['status']='skipped-recorder-finished-before-observation'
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
        try:self.capture(record_command(self.receiver.pid,self.sender,self.bundle,self.start_delivery),'record',CONSOLE_CAP,120,True)
        except Exception as exc:self.errors.append(type(exc).__name__+': '+str(exc))
        self.record_finished_utc_ns=time.time_ns();self.record_stopped.set()
    def body_started(self):
        require(self.worker is not None and self.acknowledgement is not None and self.hook is None,'One full-header phase marker after acknowledged attach only')
        self.hook=time.time_ns();self.identity('full-headers-phase-marker')
        self.phase_clocks['full_headers']={'utc_ns':self.hook,'monotonic_ns':time.monotonic_ns()}
    def finish(self,timeout=30):
        require(not self.finished,'Only one finish');self.finished=True
        receipt={'status':'failed','tool':'xctrace Time Profiler','seconds':5,'record_completion_watchdog_seconds':120,'finish_join_cap_seconds':125,'outside_actual_IBD_phase_eligible_for_CPU_hotspot_claims':False,'diagnostic_only':True,'scored':False,'target_pid':self.receiver.pid if self.receiver else None,'hook_utc_ns':self.hook,'CPU_interpretation':'PENDING observed-schema review; no percentages/gains/model','trace_bundle_path':str(self.bundle),'scope':'Exact numeric PID attach, no all-processes/launch/child-follow/sudo/fallback'}
        try:
            require(self.worker is not None,'Recording attach not reached');
            # Frozen callers pass the legacy30s hint. This unscored diagnostic
            # owns a120s command watchdog plus5s bounded completion grace.
            self.worker.join(timeout=125);require(not self.worker.is_alive(),'Profiler did not finish')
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
        receipt.update(phase_clocks=self.phase_clocks,recording_start_acknowledgement=self.acknowledgement,recorder_observation=self.recorder_observation,identity_checks=self.identities,resource_endpoints=self.endpoints,monitor_checks=self.monitor_checks,commands=self.commands,command_receipts=self.records,errors=self.errors,stop_requests=self.stop_requests,finished_utc_ns=time.time_ns(),record_finished_utc_ns=getattr(self,'record_finished_utc_ns',None))
        (self.directory/'time-profiler-receipt.json').write_text(json.dumps(receipt,indent=2)+'\n');return receipt

def prepare(directory,sender_proc):
    profile=Profile(directory,sender_proc)
    value={'status':'failed','native_qualification_required_before_receiver_launch':True}
    try:
        spec=importlib.util.spec_from_file_location('native_notify_preflight',Path(__file__).parent/'notify_start_fd.py')
        module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
        value.update(module.qualify_native())
    except BaseException as exc:
        value['error']=type(exc).__name__+': '+str(exc);raise
    finally:(profile.directory/'notification-preflight.json').write_text(json.dumps(value,indent=2)+'\n')
    return profile
