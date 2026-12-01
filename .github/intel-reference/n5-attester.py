"""Additional N5 proof from the existing native scheduler suite; never run tests."""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import re

SOURCE = 'd7e25e3520752200162129e6244b0b0d77dc3047'
TREE = '8c05fedf3757084ee8c348d659b44acf5062a48c'
ROOT_N_COMMIT_SHA256 = '633755b6c35c15352b264b13693f6253560def3290284584d72159b7df5276c3'
TEST_FILE_SHA256 = '739cc7a60fd49108f52511c11c04dec78351a1029834a01fac1112562c13c9ce'
CASES = (
    'scheduler_tests/validation_semaphore_idle_bursts_and_reentrant_fifo',
    'scheduler_tests/validation_semaphore_multiproducer_backpressure',
    'scheduler_tests/validation_semaphore_idle_stop_and_flush',
    'scheduler_tests/validation_semaphore_flush_exception_and_target_lifetime',
    'scheduler_tests/validation_worker_capacity_and_shutdown',
)
ANSI = re.compile(r'\x1b\[[0-?]*[ -/]*[@-~]')
CODE_FIELDS = ('uuid','text_section_address','text_section_bytes','text_section_sha256')
BINDING_ORIGIN = 'GitHub Actions environment; independently pin workflow head and run in completed-log admission'


class AttestationError(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise AttestationError(message)


def pin(value, length, label):
    require(type(value) is str and re.fullmatch('[0-9a-f]{'+str(length)+'}',value) is not None, label+' pin missing/invalid')


def check_config(config):
    require(isinstance(config,dict) and type(config.get('schema')) is int and config['schema']==2, 'Config schema')
    require(config.get('source')==SOURCE and config.get('tree')==TREE and config.get('test_file_sha256')==TEST_FILE_SHA256,
            'Exact N source/tree/test source required')
    require(config.get('required_native_proof_cases')==list(CASES), 'Exact additional N5 set required')
    require(config.get('root_reviewed_source_record_sha256')==ROOT_N_COMMIT_SHA256, 'Root N source-tree provenance record differs')
    require(config.get('test_file_provenance_kind')=='root-reviewed-source-tree-pin-not-native-source-file-read', 'Explicit root-reviewed provenance kind required')
    for field in ('packet_sha256','packet_manifest_sha256','qualified_json_sha256'):
        pin(config.get(field),64,field)
    pin(config.get('input_test_binary_sha256'),64,'Packet test binary')
    pin(config.get('workflow_head'),40,'Workflow head')
    require(type(config.get('run_id')) is str and re.fullmatch('[1-9][0-9]*',config['run_id']), 'Run ID missing')
    require(type(config.get('run_attempt')) is int and config['run_attempt']==1,'Only declared first run attempt')
    return config


def bind_action_environment(config, environment):
    """Explicit late context binding; this is not independent completed-run admission."""
    result=dict(config)
    actual={'workflow_head':environment.get('GITHUB_SHA'),'run_id':environment.get('GITHUB_RUN_ID')}
    try:
        actual['run_attempt']=int(environment.get('GITHUB_RUN_ATTEMPT',''))
    except (TypeError,ValueError):
        raise AttestationError('Missing actual Actions run attempt') from None
    for key,value in actual.items():
        require(result.get(key) is None or result[key]==value,'Configured '+key+' disagrees with actual Actions context')
        result[key]=value
    return check_config(result)


def canonical_sha(value):
    return hashlib.sha256((json.dumps(value,indent=2,sort_keys=True)+'\n').encode()).hexdigest()


def passing_scheduler_log(log_text, discovery_text):
    require(type(log_text) is str and type(discovery_text) is str and '\0' not in log_text and '\0' not in discovery_text,
            'Invalid full native log text')
    text=ANSI.sub('',log_text);discovery=ANSI.sub('',discovery_text)
    suite={phase:list(re.finditer(r'\b'+phase+r' test suite "scheduler_tests"',text)) for phase in ('Entering','Leaving')}
    require(all(len(v)==1 for v in suite.values()) and suite['Entering'][0].start()<suite['Leaving'][0].start(),
            'Scheduler suite did not enter/leave exactly once')
    summaries=list(re.finditer(r'^Test module "Bitcoin Core Test Suite" (has passed|has failed|was skipped|has timed out|was aborted)( with:)?\s*$',text,re.M))
    require(len(summaries)==1 and summaries[0].group(1)=='has passed' and summaries[0].group(2)==' with:' and
            suite['Leaving'][0].end()<summaries[0].start(),'Missing, duplicate, failed or partial Boost short report')
    report=text[summaries[0].end():]
    passed_cases=re.findall(r'^\s*(\d+) test cases? out of (\d+) passed\s*$',report,re.M)
    passed_assertions=re.findall(r'^\s*(\d+) assertions? out of (\d+) passed\s*$',report,re.M)
    require(len(passed_cases)==len(passed_assertions)==1,'Missing/duplicated Boost short-report counters')
    cases,total_cases=map(int,passed_cases[0]);assertions,total_assertions=map(int,passed_assertions[0])
    require(5<=cases<=total_cases and assertions>=5 and assertions==total_assertions,'Boost pass counters contradict N5 success')
    require(re.search(r'\b(?:fatal )?error: in "',text) is None and
            re.search(r'^\*\*\* .*?(?:failures?|errors?|aborted|skipped|timed out).*?(?:detected|details)',text,re.M) is None and
            re.search(r'^\s*[1-9]\d* (?:test cases?|assertions?|test suites?)(?: out of \d+)? (?:failed|aborted|timed-out)\s*$',report,re.M) is None,
            'Explicit Boost failure report contradicts zero exit')
    require(re.search(r'\b(?:Entering|Leaving) test (?:case|suite) "',report) is None,'Concatenated or partial log after report')
    covered={}
    for full_name in CASES:
        name=full_name.split('/',1)[1]
        enabled=re.findall(r'^\s*'+re.escape(name)+r'\*\s*$',discovery,re.M)
        require(len(enabled)==1,'Required N case not uniquely enabled: '+full_name)
        markers={phase:list(re.finditer(r'\b'+phase+r' test case "'+re.escape(name)+r'"',text)) for phase in ('Entering','Leaving')}
        require(all(len(v)==1 for v in markers.values()),'Required N case not completed exactly once: '+full_name)
        begin,end=markers['Entering'][0],markers['Leaving'][0]
        require(suite['Entering'][0].end()<begin.start()<end.start()<suite['Leaving'][0].start(),
                'Required N case is outside completed scheduler suite: '+full_name)
        skip=re.compile(r'\bTest (?:case|suite) "(?:scheduler_tests/)?'+re.escape(name)+r'" (?:is|was) skipped\b')
        require(skip.search(text) is None,'Required N case was skipped: '+full_name)
        covered[full_name]={'stage':'tests-scheduler','enabled_discovery_count':1,'Entering':1,'Leaving':1,
                            'status':'passed-in-completed-passing-suite'}
    return {'required_cases':covered,'boost_short_report':{'module':'Bitcoin Core Test Suite','status':'passed',
            'passed_test_cases':cases,'total_test_cases':total_cases,'passed_assertions':assertions,
            'total_assertions':total_assertions},'full_suite_entered_and_left_once':True}


def attest(config, stage, log_text, discovery_text, packet_evidence, test_identity, observed):
    check_config(config)
    require(isinstance(stage,dict) and stage.get('stage')=='tests-scheduler' and
            type(stage.get('exit_code')) is int and stage['exit_code']==0,'Original tests-scheduler stage did not pass')
    require(isinstance(observed,dict) and type(observed.get('test_binary_path')) is str and
            Path(observed['test_binary_path']).is_absolute(),'Actual native test path missing')
    require(stage.get('argv')==[observed['test_binary_path'],'--run_test=scheduler_tests','--report_level=short','--log_level=test_suite'],
            'Original full-suite command changed')
    for key in ('duration_seconds','elapsed_job_seconds'):
        require(type(stage.get(key)) is int and stage[key]>=0,'Stage completion clock missing')
    require(isinstance(packet_evidence,dict), 'Actual packet source evidence missing')
    qualified=packet_evidence.get('qualified',{});verification=packet_evidence.get('packet_verification',{})
    manifest=packet_evidence.get('manifest',{})
    require(qualified.get('status')=='built-content-verified' and qualified.get('source')==SOURCE and
            qualified.get('tree')==TREE and qualified.get('architecture')=='x86_64' and
            qualified.get('native_execution')=='pending' and qualified.get('ci') is False,
            'Actual cross-built N qualification is missing/stale')
    for field in ('static_receipt_sha256','compiled_receipt_sha256'):
        pin(qualified.get(field),64,'Qualified '+field)
    require(verification.get('status')=='passed' and verification.get('source')==SOURCE and
            verification.get('tree')==TREE and verification.get('compiler_core_version')=='19.1.7' and
            verification.get('packet_sha256')==config['packet_sha256'] and
            verification.get('manifest_sha256')==config['packet_manifest_sha256'],
            'Actual native packet verification differs')
    require(manifest.get('source')==SOURCE and manifest.get('tree')==TREE and manifest.get('architecture')=='x86_64' and
            manifest.get('compiler_core_version')=='19.1.7' and observed.get('packet_manifest_sha256')==config['packet_manifest_sha256'],
            'Actual packet manifest source/SRI differs')
    qualified_pin=manifest.get('files',{}).get('incremental/qualified.json',{})
    require(qualified_pin.get('sha256')==config['qualified_json_sha256']==observed.get('qualified_json_sha256') and
            type(qualified_pin.get('bytes')) is int and qualified_pin['bytes']>0 and
            qualified_pin['bytes']==observed.get('qualified_json_bytes'),
            'Qualified source receipt is not the exact manifest-listed artifact')
    expected_tests=manifest.get('programs',{}).get('tests',{})
    require(expected_tests.get('sha256')==config['input_test_binary_sha256'], 'Manifest input test binary differs')
    require(isinstance(test_identity,dict) and test_identity.get('status')=='passed' and test_identity.get('source')==SOURCE,
            'Native test identity missing/stale')
    original,executed=test_identity.get('input',{}),test_identity.get('executed',{})
    require(original.get('executable_sha256')==config['input_test_binary_sha256'],'Native input is not the pinned N packet test binary')
    require(original.get('uuid')==expected_tests.get('uuid'), 'Manifest/native input test UUID differs')
    pin(executed.get('executable_sha256'),64,'Actually executed native test')
    require(observed.get('executed_test_binary_sha256')==executed['executable_sha256'],'Actual native test image changed')
    require(type(original.get('uuid')) is str and re.fullmatch('[0-9a-fA-F-]{36}',original['uuid']) and
            type(original.get('text_section_address')) is int and original['text_section_address']>=0 and
            type(original.get('text_section_bytes')) is int and original['text_section_bytes']>0,'Test code identity incomplete')
    pin(original.get('text_section_sha256'),64,'Native test code')
    require(all(executed.get(k)==original[k] for k in CODE_FIELDS),'Native ad-hoc signing changed test UUID/code')
    parsed=passing_scheduler_log(log_text,discovery_text)
    return {'schema':2,'status':'passed','proof_kind':'additional-N5-existing-native-scheduler-suite-v2',
            'source':SOURCE,'tree':TREE,'test_file_sha256':TEST_FILE_SHA256,
            'test_file_provenance_kind':config['test_file_provenance_kind'],
            'root_reviewed_source_record_sha256':ROOT_N_COMMIT_SHA256,'native_test_source_file_read':False,
            'packet_sha256':config['packet_sha256'],'packet_manifest_sha256':config['packet_manifest_sha256'],
            'qualified_json_sha256':config['qualified_json_sha256'],
            'qualified_source_evidence':{k:qualified[k] for k in ('status','source','tree','architecture','native_execution','ci','static_receipt_sha256','compiled_receipt_sha256')},
            'input_test_binary_sha256':config['input_test_binary_sha256'],
            'executed_test_binary_sha256':executed['executable_sha256'],'native_test_code_identity':{k:original[k] for k in CODE_FIELDS},
            'workflow_head':config['workflow_head'],'run_id':config['run_id'],'run_attempt':config['run_attempt'],
            'binding_origin':BINDING_ORIGIN,'original_scheduler_stage':stage,'original_scheduler_stage_sha256':canonical_sha(stage),
            'full_scheduler_log_sha256':hashlib.sha256(log_text.encode()).hexdigest(),'full_scheduler_log_bytes':len(log_text.encode()),
            'original_discovery_log_sha256':hashlib.sha256(discovery_text.encode()).hexdigest(),'original_discovery_log_bytes':len(discovery_text.encode()),
            **parsed,'additional_test_execution':False,'new_stage_added':False,'original_15_proof_unchanged':True,
            'scope':'Exactly five extra N case proofs from the already executed candidate scheduler fullsuite; original 15 proofs and all original gates remain required.'}


def file_sha(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream,'sha256').hexdigest()


def bounded(path,cap):
    require(path.is_file() and not path.is_symlink() and path.stat().st_size<=cap,'Required input missing/not regular/too large: '+path.name)
    return path.read_text(encoding='utf-8')


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--config',required=True);parser.add_argument('--work',required=True);parser.add_argument('--output',required=True)
    parser.add_argument('--bind-action-environment',action='store_true')
    args=parser.parse_args()
    config=json.loads(Path(args.config).read_text())
    config=bind_action_environment(config,os.environ) if args.bind_action_environment else check_config(config)
    # Missing NULL bindings reject above, before touching work inputs/output.
    work=Path(args.work).resolve(strict=True)
    stages=[json.loads(line) for line in bounded(work/'stages.jsonl',4*2**20).splitlines() if line.strip()]
    selected=[row for row in stages if row.get('stage')=='tests-scheduler']
    require(len(selected)==1,'Missing/duplicated original tests-scheduler stage')
    def checked_json(path,cap):
        require(path.is_file() and not path.is_symlink() and path.stat().st_size<=cap,'Required packet metadata missing/not regular/too large')
        data=path.read_bytes()
        require(len(data)<=cap,'Packet metadata changed beyond bound')
        return json.loads(data),hashlib.sha256(data).hexdigest(),len(data)
    qualified,qualified_sha,qualified_bytes=checked_json(work/'packet/incremental/qualified.json',2**20)
    manifest,manifest_sha,_=checked_json(work/'packet/packet-manifest.json',4*2**20)
    verification=json.loads(bounded(work/'packet-verification.json',2**20))
    packet_evidence={'qualified':qualified,'manifest':manifest,'packet_verification':verification}
    test_identity=json.loads(bounded(work/'test-identity.json',2**20))
    binary=work/'test_bitcoin'
    require(binary.is_file() and not binary.is_symlink(),'Native executed test is not regular')
    observed={'test_binary_path':str(binary),'executed_test_binary_sha256':file_sha(binary),
              'packet_manifest_sha256':manifest_sha,'qualified_json_sha256':qualified_sha,'qualified_json_bytes':qualified_bytes}
    log=bounded(work/'logs/tests-scheduler.log',64*2**20)
    discovery=bounded(work/'unit-discovery-full.log',4*2**20)
    result=attest(config,selected[0],log,discovery,packet_evidence,test_identity,observed)
    with Path(args.output).open('x') as stream:
        stream.write(json.dumps(result,indent=2,sort_keys=True)+'\n')
    print('INTEL_N5_NATIVE_UNIT_ATTESTATION_V2_JSON='+json.dumps(result,separators=(',',':'),sort_keys=True))
    return 0


if __name__=='__main__':
    raise SystemExit(main())
