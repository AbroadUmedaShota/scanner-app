"""Local shared-memory TWAIN consumer. No device access when importing or replaying."""
import ctypes as c, mmap, uuid, struct, time, threading, subprocess, os, re
from pathlib import Path
k=c.WinDLL('kernel32',use_last_error=True)
k.CreateMutexW.argtypes=(c.c_void_p,c.c_int,c.c_wchar_p)
k.CreateMutexW.restype=c.c_void_p
k.CreateSemaphoreW.argtypes=(c.c_void_p,c.c_long,c.c_long,c.c_wchar_p)
k.CreateSemaphoreW.restype=c.c_void_p
k.WaitForSingleObject.argtypes=(c.c_void_p,c.c_uint32)
k.WaitForSingleObject.restype=c.c_uint32
k.ReleaseSemaphore.argtypes=(c.c_void_p,c.c_long,c.c_void_p)
k.CloseHandle.argtypes=(c.c_void_p,)
SLOT=64*1024**2
N=6
BATCH=40
HERE=Path(__file__).resolve().parent
BRIDGE_GUARD_NAME=r'Global\scanner_app_fi6400_twain_bridge'

def _start_bridge(args):
    # The name lasts until the last handle closes, even if the parent exits
    # or times out. No thread owns the mutex and no process waits for it.
    c.set_last_error(0)
    guard=k.CreateMutexW(None,False,BRIDGE_GUARD_NAME)
    try:
        error=c.get_last_error()
        if not guard:raise c.WinError(error)
        if error==183:raise RuntimeError('another scanner bridge is active')  # ERROR_ALREADY_EXISTS
        if error:raise c.WinError(error)
        os.set_handle_inheritable(guard,True)
        startup=subprocess.STARTUPINFO(lpAttributeList={'handle_list':[guard]})
        return subprocess.Popen(args,cwd=HERE,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,
              stderr=subprocess.STDOUT,creationflags=subprocess.CREATE_NO_WINDOW,
              startupinfo=startup,close_fds=True)
    finally:
        if guard:k.CloseHandle(guard)

def key_for(i):return f'{i//2+1:02}_'+('front' if i%2==0 else 'back')
def clock():return time.perf_counter()
def log(source,lines):
    for b in iter(source.readline,b''):
        line=b.decode('cp932','replace').strip()
        # Do not retain or stream driver identity, paths or child-process errors.
        if line.startswith(('CLOCK ', 'TIMING ', 'Open ', 'Close ', 'enable ', 'disable ',
                            'EndXfer ', 'xfer=', 'disabled_ms=')):
            lines.append(line)
    source.close()

class LocalRing:
    def __init__(self):
        self.key='FiLocal'+uuid.uuid4().hex
        self.area=mmap.mmap(-1,SLOT*N,tagname=self.key)
        self.empty=k.CreateSemaphoreW(None,N,N,self.key+'Empty')
        self.full=k.CreateSemaphoreW(None,0,N,self.key+'Full')
        if not self.empty or not self.full:raise c.WinError(c.get_last_error())
        self.lines=[]
        self.proc=None
        self.last=0
    def start(self,mode):
        if mode!='ScanTwenty' or self.proc is not None:raise RuntimeError('single invocation required')
        psh=Path(os.environ['WINDIR'])/'SysWOW64/WindowsPowerShell/v1.0/powershell.exe'
        args=[str(psh),'-NoProfile','-NonInteractive','-Sta','-File',str(HERE/'bridge.ps1'),'-Key',self.key,'-Mode',mode]
        self.proc=_start_bridge(args)
        self.reader=threading.Thread(target=log,args=(self.proc.stdout,self.lines),daemon=True)
        self.reader.start()
    def get(self,i):
        if i!=self.last: raise RuntimeError('read out of order')
        deadline=clock()+45
        while True:
            r=k.WaitForSingleObject(self.full,150)
            if not r:break
            if r!=258:raise c.WinError(c.get_last_error())
            if self.proc.poll() is not None:
                if k.WaitForSingleObject(self.full,0)==0:break
                return None
            if clock()>=deadline:raise TimeoutError('Transfer timed out')
        offset=(i%N)*SLOT
        seq,length,ts0,ts1,ts2=struct.unpack_from('<iiqqq',self.area,offset)
        if seq!=i+1 or not 54<length<=SLOT-50 or not 0<ts0<=ts1<=ts2:raise RuntimeError('invalid shared memory header')
        # Detach the bytes before giving this slot back. TWAIN can immediately use it again.
        data=self.area[offset+50:offset+50+length]
        if not k.ReleaseSemaphore(self.empty,1,None):raise c.WinError(c.get_last_error())
        self.last+=1
        return data,(ts0,ts1,ts2)
    def close(self):
        try:
            if self.proc is not None:
                self.returncode=self.proc.wait(timeout=45)
                self.reader.join(timeout=5)
                if self.reader.is_alive():raise TimeoutError('Missing driver log end')
        finally:
            self.area.close()
            k.CloseHandle(self.full)
            k.CloseHandle(self.empty)
    def measure(self,live):
        ticks=[a for a in self.lines if a.startswith('CLOCK ')]
        if len(ticks)!=1:raise RuntimeError('no unique start time')
        _,q,hz,z=ticks[0].split()
        start=int(q)/int(hz)
        rows=[[int(v) for v in a.split()[1:]] for a in self.lines if a.startswith('TIMING ')]
        if self.returncode or [r[0] for r in rows]!=list(range(1,BATCH+1)):raise RuntimeError('incomplete source')
        # Require one ordered lifecycle. A successful duplicate cannot mask
        # an earlier failure, early count=0 or unknown final pending count.
        events=[v for v in self.lines if v.startswith(('Open ', 'enable ', 'xfer=', 'EndXfer ',
                                                      'disable ', 'Close '))]
        if (not live or len(events)!=4+2*BATCH or events[:2]!=['Open 0','enable 0'] or
                events[-2:]!=['disable 0','Close 0'] or
                events[2:-2:2]!=['xfer=6']*BATCH or
                not all(re.fullmatch(r'EndXfer 0 count=[1-9]\d*',v) for v in events[3:-4:2]) or
                events[-3]!='EndXfer 0 count=0'):
            raise RuntimeError('TWAIN completion check failed')
        return dict(start=start,hz=int(hz),utc=z,transfers=rows,last_transfer_sec=rows[-1][3]/1000,
                    closed=True,pending=0,
                    disabled_sec=next((int(v.split('=')[1])/1000 for v in self.lines if v.startswith('disabled_ms=')),None))
