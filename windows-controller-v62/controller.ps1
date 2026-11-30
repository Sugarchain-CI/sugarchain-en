$ErrorActionPreference='Stop'
$ProgressPreference='SilentlyContinue'
$base=Join-Path $env:LOCALAPPDATA 'Temp\codex-en13-windows-20261130-164216'
$python=Join-Path $base 'python-v2\python.exe'
$pub=ConvertFrom-Json @'
{"helpers":{"commit":"b43fb9f85c2e0df197e17a731fb5f4c5b9b0c778","raw_prefix":"https://raw.githubusercontent.com/Sugarchain-CI/sugarchain-en/b43fb9f85c2e0df197e17a731fb5f4c5b9b0c778/windows-final-v5/","manifest_sha256":"44337f651ebc1e1a726b3a8bbe2c290049240b6fe1311e8fa8b2c8b2efe4c024"},"ucrt":{"commit":"0212cc007b5716bde99e884b4641b061b4decc27","raw_prefix":"https://raw.githubusercontent.com/Sugarchain-CI/sugarchain-en/0212cc007b5716bde99e884b4641b061b4decc27/windows-ucrt-v61/","manifest_sha256":"05361b74a0b9ad32aa5d6de207e076fe75d8489bde8fa147a584be6ce72c6329"},"msvcrt":{"commit":"0212cc007b5716bde99e884b4641b061b4decc27","raw_prefix":"https://raw.githubusercontent.com/Sugarchain-CI/sugarchain-en/0212cc007b5716bde99e884b4641b061b4decc27/windows-msvcrt-v61/","manifest_sha256":"7ae0c4e88214404bd49b4a2f97260d5ced05caa0aca9644f12bc97bcf07ddd91"}}
'@
$op=Join-Path $base 'native-execution-owner-v62.json'
$pr=Join-Path $base 'native-execution-progress-v62.json'
if ((Test-Path -LiteralPath $op) -or (Test-Path -LiteralPath $pr)) { throw 'Execution receipt exists; no restart.' }
$owner=[ordered]@{pid=$PID; start_ticks=(Get-Process -Id $PID).StartTime.ToUniversalTime().Ticks; task_root=$base; control_id='windows-fixed32-v62'}
function EnNativeJson([string]$Path,$Value) { [IO.File]::WriteAllText($Path,($Value | ConvertTo-Json -Depth 12),[Text.UTF8Encoding]::new($false)) }
EnNativeJson $op $owner
$logs=Join-Path $base 'controller-logs-v62'
New-Item -ItemType Directory -Path $logs | Out-Null
$script:stage='initializing'
function EnNativeStage([string]$Name) { $script:stage=$Name; EnNativeJson $pr ([ordered]@{stage=$Name; pid=$PID; utc=[DateTime]::UtcNow.ToString('o'); status='running'}) }
function EnNativeSha([string]$Path) {
$h=[Security.Cryptography.SHA256]::Create();$s=[IO.File]::OpenRead($Path)
try { return [BitConverter]::ToString($h.ComputeHash($s)).Replace('-','').ToLowerInvariant() }
finally { $s.Dispose();$h.Dispose() }
}
function EnNativeFetch($u,$p) { Invoke-WebRequest -UseBasicParsing -TimeoutSec 120 -Uri $u -OutFile $p }
function EnNativePacket($q,[string]$dn,[string]$mn,[int]$cn,[bool]$lg) {
$origin=$q.raw_prefix
if ($origin -notmatch '^https://raw\.githubusercontent\.com/Sugarchain-CI/sugarchain-en/[a-f0-9]{40}/[A-Za-z0-9/_-]+/$' -or $origin -notlike ('*/'+$q.commit+'/*')) { throw 'Unexpected immutable packet origin.' }
if ($mn -notmatch '^[A-Za-z0-9][A-Za-z0-9_.-]*\.json$') { throw 'Unsafe manifest name.' }
$root=Join-Path $base $dn
if (Test-Path -LiteralPath $root) { throw 'Packet destination exists; no retry.' }
if (([IO.DriveInfo]::new([IO.Path]::GetPathRoot($base))).AvailableFreeSpace -lt 2GB) { throw 'Free space below2GiB.' }
New-Item -ItemType Directory -Path $root | Out-Null
$mp=Join-Path $root $mn
EnNativeFetch ($origin+$mn) $mp
if ((EnNativeSha $mp) -ne $q.manifest_sha256) { throw 'Packet manifest SHA mismatch.' }
$manifest=Get-Content -Raw -LiteralPath $mp | ConvertFrom-Json
if ($manifest.files.Count -ne $cn) { throw 'Unexpected packet entry count.' }
$dest=$root
if ($lg) { $dest=Join-Path $root 'archives'; New-Item -ItemType Directory -Path $dest | Out-Null }
foreach ($item in $manifest.files) {
if ($item.name -notmatch '^[A-Za-z0-9][A-Za-z0-9_.-]*$' -or $item.sha256 -notmatch '^[a-f0-9]{64}$') { throw 'Unsafe packet entry.' }
if (($lg -and ($item.bytes -gt 128MB -or $item.name -notlike '*.zip')) -or (-not $lg -and $item.bytes -gt 32768)) { throw 'Entry exceeds allowance.' }
if (([IO.DriveInfo]::new([IO.Path]::GetPathRoot($base))).AvailableFreeSpace -lt ($item.bytes+2GB)) { throw 'Download violates2GiB floor.' }
$path=Join-Path $dest $item.name
EnNativeFetch ($origin+$item.name) $path
if ((EnNativeSha $path) -ne $item.sha256 -or (Get-Item -LiteralPath $path).Length -ne $item.bytes) { throw 'Packet file SHA/size mismatch.' }
}
return [pscustomobject]@{d=$root;s=$q.manifest_sha256}
}
function EnNativeRun([string[]]$av,[string]$ln) {
$text=@(& $python @av 2>&1); $code=$LASTEXITCODE
[IO.File]::WriteAllText((Join-Path $logs $ln),($text -join [Environment]::NewLine),[Text.UTF8Encoding]::new($false))
if ($code -ne 0) { throw ('Native step failed at '+$script:stage+'; log='+ (Join-Path $logs $ln)) }
}
try {
EnNativeStage 'helpers'
$hp=EnNativePacket $pub.helpers 'transport-final-v62' 'final-helper-manifest.json' 6 $false
foreach ($name in @('win_source_attestation.py','prepare-runtime-v5.py','run-windows-pairs-v5.py','summarize-windows-v3.py','TOTAL_TIME_GATE_CLARIFICATION.json','run-focused-v3.py')) { if (-not (Test-Path -LiteralPath (Join-Path $hp.d $name) -PathType Leaf)) { throw 'Missing approved helper sibling.' } }
$packets=[ordered]@{}
foreach ($crt in @('ucrt','msvcrt')) {
EnNativeStage ('download-'+$crt)
$meta=$pub.$crt
$packet=EnNativePacket $meta ('runtime-'+$crt+'-v62') 'runtime-manifest.json' 4 $true
$packets[$crt]=[ordered]@{directory=$packet.d; manifest_sha256=$packet.s}
EnNativeStage ('units-'+$crt)
EnNativeRun -av @('-I',(Join-Path $hp.d 'prepare-runtime-v5.py'),'--directory',$packet.d,'--manifest-sha256',$packet.s,'--crt',$crt,'--focused-helper',(Join-Path $hp.d 'run-focused-v3.py')) -ln ($crt+'-prepare-focused.log')
}
EnNativeStage 'fixed32'
$plan=[ordered]@{
protocol='r14-windows-physical-v2'; output=(Join-Path $base 'scored-windows-v62'); inputs=(Join-Path $base 'transport-v1');
probe=(Join-Path $base 'transport-v2\probe-thread-v2.py'); calibrator_build=(Join-Path $base 'transport-v3\cpu-calibrator-ucrt.exe.build.json');
calibrator_build_sha256='19ee037c9122459193e23a85a855fc1a70b4faa7e08920cb366d0590e81bf1bb'; packets=$packets;
publication_receipts=$pub; final_helper_directory=$hp.d; final_helper_manifest_sha256=$hp.s
}
$planPath=Join-Path $base 'native-run-plan-v62.json'
if (Test-Path -LiteralPath $planPath) { throw 'Fixed plan exists.' }
EnNativeJson $planPath $plan
EnNativeRun -av @('-I',(Join-Path $hp.d 'run-windows-pairs-v5.py'),'--plan',$planPath) -ln 'fixed32-batch.log'
EnNativeStage 'models'
$batch=Join-Path $base 'scored-windows-v62\result.json'
EnNativeRun -av @('-I',(Join-Path $hp.d 'summarize-windows-v3.py'),'--batch',$batch,'--model-directory',(Join-Path $base 'model-v2')) -ln 'model-summary.log'
$sp=Join-Path $base 'scored-windows-v62\public-summary.json'
if ((Get-Item -LiteralPath $sp).Length -gt 8192) { throw 'Summary exceeds8KiB; no relay.' }
$summary=[IO.File]::ReadAllText($sp)
$result=$summary | ConvertFrom-Json
$accepted=$result.batch_passed -and $result.all32_case_proofs_passed -and $result.all_models_qualified -and $result.all_candidate_under20 -and $result.all_primary_total_software_gates -and ($result.startup_source_proofs.receiver_passed -eq 32) -and ($result.startup_source_proofs.sender_passed -eq 32)
EnNativeJson $pr ([ordered]@{stage='complete'; status=$(if($accepted){'accepted'}else{'gates-unmet'}); summary=$sp; summary_sha256=(EnNativeSha $sp); owner=$owner; actual_cases=32})
Write-Output $summary
if ($accepted) { exit 0 } else { exit 2 }
} catch {
$message=$_.Exception.Message
if ($message.Length -gt 800) { $message=$message.Substring(0,800) }
$failure=[ordered]@{status='failed'; stage=$script:stage; error=$message; progress=$pr; logs=$logs; existing_user_apps_stopped=$false; no_favorable_retry=$true}
EnNativeJson $pr $failure
$failure | ConvertTo-Json -Compress
exit 1
}
