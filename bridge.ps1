param(
 [Parameter(Mandatory=$true)][ValidatePattern('^FiLocal[a-f0-9]{32}$')][string]$Key,
 [Parameter(Mandatory=$true)][ValidateSet('ScanTwenty')][string]$Mode,
 [Parameter(Mandatory=$true)][string]$Sheets
)
$ErrorActionPreference='Stop'
if([Environment]::Is64BitProcess -or [Threading.Thread]::CurrentThread.ApartmentState -ne 'STA'){throw 'x86 STA only'}
if($env:FI_LOCAL_TWENTY -cne 'once'){throw 'Use fast_twenty.ps1 for acquisition.'}
if($Sheets -ceq 'all'){$xferCount=-1}
elseif($Sheets -cmatch '^[1-9][0-9]{0,2}\z' -and [int]$Sheets -le 500){$xferCount=2*[int]$Sheets}
else{throw 'Invalid sheet plan.'}
$drv=Join-Path $env:WINDIR 'twain_32\Fjicube'
$ds=Join-Path $env:FI_RUNTIME_DIR 'Fjic4000.ds'
if($Mode -eq 'ScanTwenty'){
 function Get-LocalSourceDigest([string]$Path) {
  $hash=[Security.Cryptography.SHA256]::Create()
  $inputFile=[IO.File]::OpenRead($Path)
  try {return [BitConverter]::ToString($hash.ComputeHash($inputFile))}
  finally {$inputFile.Dispose();$hash.Dispose()}
 }
 if((Get-LocalSourceDigest $ds) -ne (Get-LocalSourceDigest "$drv\Fjicwrap.wrp")){throw 'Unexpected source'}
 $env:PATH="$drv;$drv\DeviceCtl;$env:PATH"
 [Environment]::CurrentDirectory=$drv
}
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
using System.Windows.Forms;
class NativeDevice {
 [DllImport("kernel32", CharSet=CharSet.Unicode,SetLastError=true)] public static extern IntPtr LoadLibrary(string file);
 [DllImport("kernel32", CharSet=CharSet.Ansi,ExactSpelling=true)] public static extern IntPtr GetProcAddress(IntPtr mod,string name);
 [DllImport("kernel32",CharSet=CharSet.Unicode)] public static extern bool SetDllDirectory(string name);
 [UnmanagedFunctionPointer(CallingConvention.StdCall)] public delegate ushort Entry(IntPtr a,uint dg,ushort dat,ushort msg,IntPtr data);
}
public class LocalProbe {
 static IntPtr buf(int n){var x=Marshal.AllocHGlobal(n);Marshal.Copy(new byte[n],0,x,n);return x;}
 static IntPtr a=buf(512),b=buf(512);
 static void wr(int o,int v){Marshal.WriteInt16(a,o,(short)v);}
 static void st(int o,string s){var v=System.Text.Encoding.ASCII.GetBytes(s);Marshal.Copy(v,0,a+o,v.Length);}
 static NativeDevice.Entry call;

 [DllImport("kernel32")] static extern IntPtr GlobalLock(IntPtr h);
 [DllImport("kernel32")] static extern bool GlobalUnlock(IntPtr h);
 [DllImport("kernel32")] static extern IntPtr GlobalFree(IntPtr h);
 [DllImport("kernel32")] static extern IntPtr GlobalAlloc(uint f,uint n);
 static int R(IntPtr p,int o){return (ushort)Marshal.ReadInt16(p,o);}
 static int I(IntPtr p,int o){return Marshal.ReadInt32(p,o);}
 static void W(IntPtr p,int o,int v){Marshal.WriteInt16(p,o,(short)v);}
 static int CC(){var c=buf(16);try{int r=call(a,1,8,1,c);return r==0?R(c,0):-r;}finally{Marshal.FreeHGlobal(c);}}
 static int query(int id,int msg=2,bool verbose=true,int expectedType=-1){
 var cap=buf(32);W(cap,0,id);W(cap,2,0xffff);
 int ret=call(a,1,1,(ushort)msg,cap);
 if(ret!=0){if(verbose)Console.WriteLine("cap {0:X4} ret={1} cc={2}",id,ret,CC());Marshal.FreeHGlobal(cap);return -999;}
 var handle=Marshal.ReadIntPtr(cap,4);var c=GlobalLock(handle);int res=-999;
 try{
 if(c==IntPtr.Zero)return -999;
 if(expectedType>=0 && GlobalSize(handle).ToUInt64()<6)return -999;
 int typ=R(c,0),co=R(cap,2);
 // Safety decisions require a typed TW_ONEVALUE from MSG_GETCURRENT.
 if(expectedType>=0 && (typ!=expectedType || co!=5))return -999;
 int n=co==5?1:co==6?5:I(c,2),off=co==5||co==6?2:co==3?6:14;
 int step=co==6?4:typ==0||typ==3?1:typ==1||typ==4||typ==6?2:typ==8?16:4;
 if(verbose)Console.Write("cap {0:X4} co{1} t{2} n{3}: ",id,co,typ,n);
 for(int ii=0;ii<Math.Min(n,700);ii++){
  int d=off+step*ii;
  int v=step==1?Marshal.ReadByte(c,d):step==2?R(c,d):I(c,d);
  if(typ==1)v=(short)v;
  if(ii==(co==4?I(c,6):co==6?4:0))res=v;
  if(verbose){ if(id==0x1005)Console.Write("{0:X4} ",v);else if(typ==8)Console.Write("({0},{1},{2},{3}) ",R(c,d),R(c,d+4),R(c,d+8),R(c,d+12));else if(typ==7)Console.Write("{0:F3} ",(short)R(c,d)+R(c,d+2)/65536.0);else Console.Write("{0} ",v);}
 }
 if(verbose)Console.WriteLine();
 return res;
 }finally{if(c!=IntPtr.Zero)GlobalUnlock(handle);GlobalFree(handle);Marshal.FreeHGlobal(cap);}
 }

 static int set(int id,int typ,int v){
  IntPtr cap=buf(16);W(cap,0,id);W(cap,2,5);IntPtr h=GlobalAlloc(0x42,32);var q=GlobalLock(h);
  W(q,0,typ);Marshal.WriteInt32(q,2,v);GlobalUnlock(h); Marshal.WriteIntPtr(cap,4,h);
  var rc=call(a,1,1,6,cap);Console.WriteLine("set {0:X4}={1} return={2} cc={3}",id,v,rc,rc==0?0:CC());
  GlobalFree(h);Marshal.FreeHGlobal(cap);return rc;
 }
 static void require(int id,int v,int expectedType=-1){
  int now=query(id,2,true,expectedType);
  if(now!=v)throw new Exception("Did not confirm value: "+id.ToString("X4")+" got "+now+" expected "+v);
 }
 static void select(int id,int typ,int v){if(query(id,2,false)!=v)set(id,typ,v);}

 [DllImport("user32")] static extern bool PeekMessage(IntPtr msg,IntPtr win,uint min,uint max,uint remove);
 [DllImport("user32")] static extern bool TranslateMessage(IntPtr msg);
 [DllImport("user32")] static extern IntPtr DispatchMessage(IntPtr msg);
 [DllImport("kernel32")] static extern UIntPtr GlobalSize(IntPtr h);

 // One writer, one reserved slot. No queue of prefetched transfers.
 const int Slot=64*1024*1024;
 const int Header=50; // DIB at byte 64, preceded by the 14-byte BMP file header
 static System.IO.MemoryMappedFiles.MemoryMappedFile memory;
 static System.Threading.Semaphore empty,full;
 static System.Threading.EventWaitHandle request,permit,stop;
 static System.Threading.WaitHandle owner;
 static long slotBegin,slotReady;
 sealed class ReceiverHandle : System.Threading.WaitHandle {
  public ReceiverHandle(){
   int inherited;
   if(!int.TryParse(Environment.GetEnvironmentVariable("FI_RECEIVER_HANDLE"),out inherited) || inherited<=0)
    throw new Exception("Missing receiver handle");
   SafeWaitHandle=new Microsoft.Win32.SafeHandles.SafeWaitHandle(new IntPtr(inherited),true);
  }
 }
 static void checkReceiver(){
  if(stop.WaitOne(0) || owner.WaitOne(0))throw new Exception("Receiver stopped");
 }
 static void waitFor(System.Threading.WaitHandle signal){
  // Cancellation wins if the permit and receiver exit are both signalled.
  int result=System.Threading.WaitHandle.WaitAny(new System.Threading.WaitHandle[]{stop,owner,signal},30000);
  if(result!=2)throw new Exception("Receiver stopped or timed out");
 }
 static void reserve(){
  slotBegin=System.Diagnostics.Stopwatch.GetTimestamp();
  waitFor(empty);
  request.Set();
  waitFor(permit);
  checkReceiver();
  slotReady=System.Diagnostics.Stopwatch.GetTimestamp();
 }
 [DllImport("msvcrt.dll",CallingConvention=CallingConvention.Cdecl)]
 static extern IntPtr memcpy(IntPtr dest, IntPtr src, UIntPtr count);
 static void publish(IntPtr c,long size,int index) {
  if(size<40||size>Slot-64||c==IntPtr.Zero)throw new Exception("Invalid DIB");
  int head=I(c,0),width=I(c,4),height=I(c,8),depth=R(c,14),comp=I(c,16);
  if(head!=40||depth!=24||comp!=0||width<100||width>5000||Math.Abs(height)>6000||Math.Abs(height)<100)
    throw new Exception("Unexpected DIB format");
  int len=checked(head+((width*3+3)&~3)*Math.Abs(height));
  if(len>size || len>Slot-64)throw new Exception("Truncated or oversized DIB");
  using(var view=memory.CreateViewAccessor(0,Slot,System.IO.MemoryMappedFiles.MemoryMappedFileAccess.ReadWrite)){
   var p=view.SafeMemoryMappedViewHandle.DangerousGetHandle();
   Marshal.WriteInt32(p,0,index+1); Marshal.WriteInt32(p,4,len+14);
   Marshal.WriteInt64(p,8,slotBegin);Marshal.WriteInt64(p,16,slotReady);
   W(p,Header,0x4d42);Marshal.WriteInt32(p,Header+2,len+14);
   Marshal.WriteInt32(p,Header+6,0);Marshal.WriteInt32(p,Header+10,head+14);
   memcpy(p+64,c,(UIntPtr)(uint)len);
   Marshal.WriteInt64(p,24,System.Diagnostics.Stopwatch.GetTimestamp());
   GC.KeepAlive(view);
  }
  full.Release();
 }
 static void saveDib(IntPtr handle,int index) {
  if(handle==IntPtr.Zero)throw new Exception("No image");
  var c=GlobalLock(handle);
  try{ publish(c,(long)GlobalSize(handle).ToUInt64(),index); }
  finally{if(c!=IntPtr.Zero)GlobalUnlock(handle);GlobalFree(handle);}
 }
 static void beginClock(){
  Console.WriteLine("CLOCK {0} {1} {2}", System.Diagnostics.Stopwatch.GetTimestamp(),System.Diagnostics.Stopwatch.Frequency,DateTime.UtcNow.ToString("o"));
 }
 const int MaxFaces=1000;
 public static void Begin(string key,string mode,string driver,string source,int count){
  if(count!=-1 && (count<2 || count>MaxFaces || count%2!=0))throw new Exception("Invalid transfer count");
  using(owner=new ReceiverHandle())
  using(stop=System.Threading.EventWaitHandle.OpenExisting(key+"Stop"))
  using(request=System.Threading.EventWaitHandle.OpenExisting(key+"Request"))
  using(permit=System.Threading.EventWaitHandle.OpenExisting(key+"Permit"))
  using(memory=System.IO.MemoryMappedFiles.MemoryMappedFile.OpenExisting(key))
  using(empty=System.Threading.Semaphore.OpenExisting(key+"Empty"))
  using(full=System.Threading.Semaphore.OpenExisting(key+"Full")){
   checkReceiver();
   if(mode=="ScanTwenty"){Run(driver,source,count);}
   else throw new Exception("No mode selected");
  }
 }
 static void scan(IntPtr parent,int count){
 IntPtr ui=buf(32),ev=buf(16),msg=buf(64),ptr=buf(16),pending=buf(16),info=buf(96);
 Marshal.WriteIntPtr(ui,4,parent);Marshal.WriteIntPtr(ev,msg);
 var clock=System.Diagnostics.Stopwatch.StartNew();
 beginClock();
 reserve(); // Even enabling the source needs the first consumer request.
 int r=call(a,1,9,0x502,ui);
 if(r!=0)throw new Exception("Enable failed, status="+CC());
 bool ready=false;int events=0;
 try{
 Console.WriteLine("enable "+r);
 var t=System.Diagnostics.Stopwatch.StartNew();
 while(!ready && t.Elapsed.TotalSeconds<10){
 checkReceiver();
 if(!PeekMessage(msg,IntPtr.Zero,0,0,1)){System.Threading.Thread.Sleep(80);Marshal.Copy(new byte[32],0,msg,32);Marshal.WriteIntPtr(msg,parent);}
 W(ev,4,0);r=call(a,1,2,0x601,ev);int note=R(ev,4);
 if(events++<10||note!=0)Console.WriteLine("event {0:X} rc={1} notice={2:X}",I(msg,4),r,note);
 if(note==0x101)ready=true;
 if(!ready&&events==9){var test=call(a,2,0x101,1,info);Console.WriteLine("ImageInfo status {0} code {1} {2}x{3} {4}dpi",test,test==0?0:CC(),I(info,8),I(info,12),R(info,0));if(test==0 && R(info,0)==300 && I(info,8)!=0)ready=true;}
 if(note==0x102||note==0x103)throw new Exception("Close requested");
 if(r!=4 && I(msg,4)!=0){TranslateMessage(msg);DispatchMessage(msg);}
 }
 Console.WriteLine("ready="+ready+" events="+events);
 if(!ready)throw new Exception("No TWAIN ready notification. Inspect scanner before retrying.");
 int limit=count==-1?MaxFaces:count;
 for(int i=0;i<limit;i++){
 if(i>0)reserve();
 checkReceiver();
 long begin=clock.ElapsedMilliseconds;r=call(a,2,0x101,1,info);Console.WriteLine("image info {0} resolution {1} x {2} size {3} x {4}",r,R(info,0),R(info,4),I(info,8),I(info,12));
 if(r!=0||R(info,0)!=300||R(info,4)!=300)throw new Exception("Bad image info "+CC());
 checkReceiver();
 Marshal.WriteIntPtr(ptr,IntPtr.Zero);r=call(a,2,0x104,1,ptr);
 long rec=clock.ElapsedMilliseconds;
 try{
 Console.WriteLine("xfer="+r);
 if(r!=6)throw new Exception("Transfer failed "+CC());
 saveDib(Marshal.ReadIntPtr(ptr),i);Console.WriteLine("TIMING {0} {1} {2} {3}",i+1,begin,rec,clock.ElapsedMilliseconds);
 }finally{
  W(pending,0,0xffff); // Unknown until ENDXFER explicitly reports zero.
  int end=call(a,1,5,0x701,pending);
  ready=R(pending,0)!=0;
  Console.WriteLine("EndXfer "+end+" count="+R(pending,0));
  if(end!=0)throw new Exception("EndXfer failed");
 }
 if(!ready){
  if((i+1)%2!=0 || (count!=-1 && i+1!=count))throw new Exception("Incomplete duplex batch");
  break;
 }
 if(i+1==limit)throw new Exception("Unexpected pending images");
 }
 }finally{
 // A dead receiver can also break stdout. Still attempt disable and close.
 try{
  if(ready)Console.WriteLine("reset "+call(a,1,5,7,pending));
 }finally{
  int disabled=call(a,1,9,0x501,ui);
  Console.WriteLine("disable "+disabled);Console.WriteLine("disabled_ms="+clock.ElapsedMilliseconds);
  if(disabled!=0)throw new Exception("Disable failed");
 }
 }
 // The DS is back in state 4. Do not issue a transfer to probe for more paper.
 if(count==-1){
  require(0x1003,0,6); // CAP_FEEDERLOADED, TW_BOOL
  Console.WriteLine("FeederLoaded 0");
 }
 }
 static void Run(string driver,string source,int count){
 NativeDevice.SetDllDirectory(driver);
 var h=NativeDevice.LoadLibrary(source); if(h==IntPtr.Zero)throw new System.ComponentModel.Win32Exception();
 var p=NativeDevice.GetProcAddress(h,"DS_Entry");if(p==IntPtr.Zero)throw new Exception("No TWAIN entry");
 call=(NativeDevice.Entry)Marshal.GetDelegateForFunctionPointer(p,typeof(NativeDevice.Entry));
 wr(0,1);wr(4,1);wr(8,13);wr(10,81);wr(46,1);wr(48,9);wr(50,3);
 st(54,"Local");st(88,"Scan");st(122,"OnePass Verify");
 var rc=call(a,1,3,1,b);
 var name=Marshal.PtrToStringAnsi(b+122);
 Console.WriteLine("Identity code={0} maker={1} family={2} name={3}",rc,Marshal.PtrToStringAnsi(b+54),Marshal.PtrToStringAnsi(b+88),name);
 if(rc!=0||name!="PaperStream IP fi-6400dj")throw new Exception("Different device");
 using(var form=new Form()){
 var parent=form.Handle;
 Console.WriteLine("Opening...");
 checkReceiver();
 Marshal.WriteInt32(b,0,2);var open=call(a,1,3,0x401,b);
 if(open!=0){throw new Exception("Open failed "+CC());}
 try{
 Console.WriteLine("Open {0}",open);
 checkReceiver();
 select(0x1002,6,1);select(0x1013,6,1);select(0x101,4,2);select(0x102,4,0);select(0x1118,7,300);select(0x1119,7,300);
 select(0x1122,4,11);select(0x1152,6,0);select(0x1151,6,0);select(0x1150,6,0);select(0x1149,4,4);select(0x103,4,0);select(0x100B,6,0);select(0x1134,2,-2);
 // CAP_XFERCOUNT is signed TWTY_INT16: faces in duplex mode, or -1.
 if(set(1,1,count)!=0)throw new Exception("Transfer count setting failed");
 select(0x1100,6,0);select(0x110a,7,255);query(0x1100);query(0x110a);query(0x1101);query(0x1103);require(0x100f,1);require(0x1002,1);require(0x1003,1,6);require(0x1013,1);require(0x101,2);require(0x1118,300);require(0x1119,300);require(0x112B,24);require(0x1149,4);require(0x1150,0);require(0x103,0);require(0x1134,-2);query(0x103f);query(0x1042);require(0x1100,0);require(0x110a,255);require(0x1151,0);require(0x1152,0);require(0x1122,11);
 require(1,count,1);
 Console.WriteLine("XferCount "+count);
 scan(parent,count);
 }finally{
  int closed=call(a,1,3,0x402,b);
  Console.WriteLine("Close "+closed);
  if(closed!=0)throw new Exception("Close failed");
 }
 }

 }
}
'@ -ReferencedAssemblies System.Windows.Forms,System.Drawing,System.Core
[LocalProbe]::Begin($Key,$Mode,$drv,$ds,$xferCount)
