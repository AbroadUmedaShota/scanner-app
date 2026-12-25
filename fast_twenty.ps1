[CmdletBinding(DefaultParameterSetName='Check')]
param(
 [Parameter(Mandatory=$true,ParameterSetName='Scan')][switch]$ScanTwenty,
 [Parameter(Mandatory=$true,ParameterSetName='Archive')][ValidatePattern('^scan_\d{8}_\d{6}_\d{6}$')][string]$ReplayRun
)
$ErrorActionPreference='Stop'
$py=(Get-Command python.exe -ErrorAction Stop).Source
$admitted=[Diagnostics.Stopwatch]::StartNew()
Write-Output ('CHECK_START '+(Get-Date -Format o))
$mutex=[Threading.Mutex]::new($false,'Local\fi6400_onepass_interactive')
$held=$false
$vars=@('OMP_NUM_THREADS','OPENBLAS_NUM_THREADS','MKL_NUM_THREADS','FI_LOCAL_TWENTY')
$old=@{}
foreach($name in $vars){$old[$name]=[Environment]::GetEnvironmentVariable($name,'Process')}
try {
 $held=$mutex.WaitOne(0)
 if(!$held){throw 'Another scanner session is active.'}
 $env:OMP_NUM_THREADS='1'
 $env:OPENBLAS_NUM_THREADS='1'
 $env:MKL_NUM_THREADS='1'
 if(!$ReplayRun){
   & $py -B (Join-Path $PSScriptRoot 'verify_runtime.py')
   if($LASTEXITCODE -ne 0){throw 'Driver or profile verification failed.'}
   if((Get-Process 'PFU.PaperStream.Capture','fjictwsv' -ErrorAction SilentlyContinue) -or (Get-Process FjLaunch -ErrorAction SilentlyContinue | Where-Object {$_.MainWindowHandle -ne [IntPtr]::Zero})){
     throw 'Other scanner application is open.'
   }
   if(!$ScanTwenty){Write-Output 'Check only. No feed. Profiles and runtime match.';return}
 }
 $operation=@(if($ScanTwenty){'ScanTwenty'}else{'Archive';'--recording';$ReplayRun})
 if($ScanTwenty){$env:FI_LOCAL_TWENTY='once'}
 $watch=[Diagnostics.Stopwatch]::StartNew()
 & $py -B -X utf8 -u (Join-Path $PSScriptRoot 'fast_batch.py') @operation
 $rc=$LASTEXITCODE
 Write-Output ('Worker ms='+$watch.ElapsedMilliseconds+' WITH_PREFLIGHT_MS='+$admitted.ElapsedMilliseconds)
 if($rc -ne 0){throw 'Review source.log, raw and run.json. No automatic retry.'}
} finally {
 foreach($name in $vars){[Environment]::SetEnvironmentVariable($name,$old[$name],'Process')}
 if($held){$mutex.ReleaseMutex()}
 $mutex.Dispose()
}
