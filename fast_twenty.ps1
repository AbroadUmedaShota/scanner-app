[CmdletBinding(DefaultParameterSetName='Check')]
param(
 [Parameter(Mandatory=$true,ParameterSetName='Scan')][switch]$ScanTwenty,
 [Parameter(ParameterSetName='Scan')][string]$ResumeFrom,
 [Parameter(ParameterSetName='Scan')][string]$GuiRun,
 [Parameter(Mandatory=$true,ParameterSetName='Archive')][string]$ReplayRun
)
$ErrorActionPreference='Stop'
if($PSBoundParameters.ContainsKey('GuiRun') -and
   (!$ScanTwenty -or $PSBoundParameters.ContainsKey('ResumeFrom') -or $GuiRun -cnotmatch '^scan_[0-9]{8}_[0-9]{6}_[0-9]{6}\z')){
 [Console]::Error.WriteLine('Invalid reserved scan.')
 exit 2
}
if($PSCmdlet.ParameterSetName -eq 'Archive' -and $ReplayRun -cnotmatch '^(scan|sim)_\d{8}_\d{6}_\d{6}\z'){
 [Console]::Error.WriteLine('Specify a local recording ID.')
 exit 2
}
if($PSBoundParameters.ContainsKey('ResumeFrom')){
 if(!$ScanTwenty -or $ResumeFrom -cnotmatch '^scan_\d{8}_\d{6}_\d{6}\z'){
   [Console]::Error.WriteLine('Full reacquisition requires -ScanTwenty and a previous scan ID.')
   exit 2
 }
 try {
   $answer=Read-Host "Check the feeder and prior run $ResumeFrom. A new run will feed all 20 sheets from the beginning. Type RELOAD to confirm"
 } catch {
   $answer=$null
 }
 if($answer -cne 'RELOAD'){
   [Console]::Error.WriteLine('Reacquisition cancelled. No feed.')
   exit 2
 }
}
$admitted=[Diagnostics.Stopwatch]::StartNew()
Write-Output ('CHECK_START '+(Get-Date -Format o))
$mutex=[Threading.Mutex]::new($false,'Local\fi6400_onepass_interactive')
$held=$false
$vars=@('OMP_NUM_THREADS','OPENBLAS_NUM_THREADS','MKL_NUM_THREADS','FI_LOCAL_TWENTY','FI_CONFIRMED_REACQUISITION')
$old=@{}
foreach($name in $vars){$old[$name]=[Environment]::GetEnvironmentVariable($name,'Process')}
try {
 $failure='Python is unavailable or the scanner is busy.'
 $py=(Get-Command python.exe -ErrorAction Stop).Source
 $held=$mutex.WaitOne(0)
 if(!$held){throw 'Another scanner session is active.'}
 $env:OMP_NUM_THREADS='1'
 $env:OPENBLAS_NUM_THREADS='1'
 $env:MKL_NUM_THREADS='1'
 if(!$ReplayRun){
   $failure='Check PaperStream IP, the driver baseline and profiles. Close other scanner applications.'
   & $py -B (Join-Path $PSScriptRoot 'verify_runtime.py') 2>$null | Out-Null
   if($LASTEXITCODE -ne 0){throw 'Driver or profile verification failed.'}
   if((Get-Process 'PFU.PaperStream.Capture','fjictwsv' -ErrorAction SilentlyContinue) -or (Get-Process FjLaunch -ErrorAction SilentlyContinue | Where-Object {$_.MainWindowHandle -ne [IntPtr]::Zero})){
     throw 'Other scanner application is open.'
   }
   if(!$ScanTwenty){Write-Output 'Check only. No feed. Profiles and runtime match.';return}
 }
 $operation=@(if($ScanTwenty){'ScanTwenty'}else{'Archive';'--recording';$ReplayRun})
 if($GuiRun){$operation+=@('--gui-run',$GuiRun)}
 if($ResumeFrom){
   $operation+=@('--resume-from',$ResumeFrom)
   $env:FI_CONFIRMED_REACQUISITION=$ResumeFrom
 }
 if($ScanTwenty){$env:FI_LOCAL_TWENTY='once'}
 $watch=[Diagnostics.Stopwatch]::StartNew()
 $failure='Check the feeder and use verify_fast.py --list before another attempt. No automatic retry.'
 & $py -B -X utf8 -u (Join-Path $PSScriptRoot 'fast_batch.py') @operation 2>$null
 $rc=$LASTEXITCODE
 Write-Output ('Worker ms='+$watch.ElapsedMilliseconds+' WITH_PREFLIGHT_MS='+$admitted.ElapsedMilliseconds)
 if($rc -ne 0){throw $failure}
} catch {
 # Error records can include absolute script paths and driver diagnostics.
 [Console]::Error.WriteLine($failure)
 exit 2
} finally {
 foreach($name in $vars){[Environment]::SetEnvironmentVariable($name,$old[$name],'Process')}
 if($held){$mutex.ReleaseMutex()}
 $mutex.Dispose()
}
