#!/usr/bin/env python3
"""Build and KAT-check the frozen, independent x86-64 diagnostic kernel."""
import argparse,hashlib,json,os,platform,subprocess,re
from pathlib import Path
ap=argparse.ArgumentParser(description=__doc__)
ap.add_argument('--cxx',required=True)
ap.add_argument('--output',type=Path,required=True)
ap.add_argument('--extra-link',action='append',default=[])
ap.add_argument('--defer-native-kat',action='store_true',help='Cross target: require KAT on native target, never emulate')
a=ap.parse_args();root=Path(__file__).resolve().parent;src=root/'cpu-calibrator.cpp';kat=json.loads((root/'known-answer-vectors.json').read_text())
sha=lambda p:hashlib.sha256(Path(p).read_bytes()).hexdigest()
assert sha(src)==kat['source_sha256']
flags=['-std=c++17','-O2','-fno-lto','-fno-stack-protector','-march=x86-64','-mtune=generic','-pthread']
a.output.parent.mkdir(parents=True,exist_ok=True)
cmd=[a.cxx,*flags,str(src),'-o',str(a.output),*a.extra_link]
version=subprocess.run([a.cxx,'--version'],check=True,text=True,capture_output=True).stdout
assert re.search(r'clang version 19\.1\.7(?:\D|$)',version), 'Qualified calibration requires Clang 19.1.7 on every host'
assert not any(x.startswith(('-O','-march=','-mtune=','-flto')) for x in a.extra_link), 'Do not override the frozen kernel optimization/ISA profile'
subprocess.run(cmd,check=True)
# Cross PE binaries are KAT-checked on their actual target by the native job.
cross_target=a.defer_native_kat or (a.output.suffix.lower()=='.exe' and os.name!='nt')
result=None
if not cross_target:
 p=subprocess.run([str(a.output),'--kat'],check=True,text=True,capture_output=True);result=json.loads(p.stdout);assert result['kat']=='passed' and result['vectors']==kat['vectors']
receipt={'protocol':'r14-hwcal-v1','source_sha256':sha(src),'binary_sha256':sha(a.output),'compiler':version,'compiler_core_version':'19.1.7','calibration_build_qualified':True,'command':cmd,'ISA':'baseline x86-64; generic tuning; unsigned64 kernel semantics','target_KAT':result or 'Not executed: cross-built PE must pass KAT on the native target','kernel_scope':'Independent fixed scalar/cache work; not product code; compiler and OS influence are recorded, not pure CPU correction.'}
a.output.with_suffix(a.output.suffix+'.build.json').write_text(json.dumps(receipt,indent=2)+'\n')
print(json.dumps({'status':'built','binary':str(a.output),'binary_sha256':receipt['binary_sha256'],'KAT':result['kat'] if result else 'pending native target'}))
