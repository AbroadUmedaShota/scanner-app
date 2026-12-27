"""Local shared-memory TWAIN consumer. No device access when importing or replaying."""
import _winapi
import ctypes as c, mmap, uuid, struct, time, threading, subprocess, os, re
from pathlib import Path
from scan_plan import DEFAULT_SHEETS, MAX_FACES, target_faces, validate_sheets
k=c.WinDLL('kernel32',use_last_error=True)
k.CreateMutexW.argtypes=(c.c_void_p,c.c_int,c.c_wchar_p)
k.CreateMutexW.restype=c.c_void_p
k.CreateSemaphoreW.argtypes=(c.c_void_p,c.c_long,c.c_long,c.c_wchar_p)
k.CreateSemaphoreW.restype=c.c_void_p
k.ReleaseSemaphore.argtypes=(c.c_void_p,c.c_long,c.c_void_p)
k.CloseHandle.argtypes=(c.c_void_p,)
SLOT=64*1024**2
# A slot is reserved before each transfer. No prefetched faces are queued.
N=1
TRANSFER_TIMEOUT=45
BATCH=40  # Legacy 20-sheet recordings.
HERE=Path(__file__).resolve().parent
BRIDGE_GUARD_NAME=r'Global\scanner_app_fi6400_twain_bridge'

def _start_bridge(args):
    # The name lasts until the last handle closes, even if the parent exits
    # or times out. No thread owns the mutex and no process waits for it.
    c.set_last_error(0)
    guard=k.CreateMutexW(None,False,BRIDGE_GUARD_NAME)
    owner=None
    try:
        error=c.get_last_error()
        if not guard:raise c.WinError(error)
        if error==183:raise RuntimeError('another scanner bridge is active')  # ERROR_ALREADY_EXISTS
        if error:raise c.WinError(error)
        os.set_handle_inheritable(guard,True)
        # Wait on this specific receiver's lifetime, even if its PID is reused.
        current=_winapi.GetCurrentProcess()
        owner=_winapi.DuplicateHandle(current,current,current,_winapi.SYNCHRONIZE,True)
        startup=subprocess.STARTUPINFO(lpAttributeList={'handle_list':[guard,owner]})
        return subprocess.Popen(args,cwd=HERE,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,
              stderr=subprocess.STDOUT,creationflags=subprocess.CREATE_NO_WINDOW,
              env=dict(os.environ,FI_RECEIVER_HANDLE=str(owner)),
              startupinfo=startup,close_fds=True)
    finally:
        if owner:_winapi.CloseHandle(owner)
        if guard:k.CloseHandle(guard)

def key_for(i):return f'{i//2+1:02}_'+('front' if i%2==0 else 'back')
def clock():return time.perf_counter()
def log(source,lines):
    for b in iter(source.readline,b''):
        line=b.decode('cp932','replace').strip()
        # Do not retain or stream driver identity, paths or child-process errors.
        if line.startswith(('CLOCK ', 'TIMING ', 'Open ', 'Close ', 'enable ', 'disable ',
                            'EndXfer ', 'xfer=', 'disabled_ms=', 'XferCount ', 'FeederLoaded ', 'reset ')):
            lines.append(line)
    source.close()

class LocalRing:
    def __init__(self,sheets=DEFAULT_SHEETS):
        self.sheets=validate_sheets(sheets)
        self.key='FiLocal'+uuid.uuid4().hex
        self.area=mmap.mmap(-1,SLOT*N,tagname=self.key)
        self._handles=[]
        def handle(value):
            if not value:raise c.WinError(c.get_last_error())
            self._handles.append(value)
            return value
        try:
            self.empty=handle(k.CreateSemaphoreW(None,N,N,self.key+'Empty'))
            self.full=handle(k.CreateSemaphoreW(None,0,N,self.key+'Full'))
            self.request=handle(_winapi.CreateEventW(0,False,False,self.key+'Request'))
            self.permit=handle(_winapi.CreateEventW(0,False,False,self.key+'Permit'))
            self.stop=handle(_winapi.CreateEventW(0,True,False,self.key+'Stop'))
        except BaseException:
            self._dispose()
            raise
        self._reading=threading.Lock()
        self._closing=threading.Lock()
        self._closed=self._aborted=False
        self.lines=[]
        self.proc=None
        self.returncode=None
        self.last=0
    def start(self,mode):
        if mode!='ScanTwenty' or self._closed or self.proc is not None:raise RuntimeError('single invocation required')
        psh=Path(os.environ['WINDIR'])/'SysWOW64/WindowsPowerShell/v1.0/powershell.exe'
        sheets=validate_sheets(self.sheets)
        args=[str(psh),'-NoProfile','-NonInteractive','-Sta','-File',str(HERE/'bridge.ps1'),
              '-Key',self.key,'-Mode',mode,'-Sheets','all' if sheets is None else str(sheets)]
        self.proc=_start_bridge(args)
        self.reader=threading.Thread(target=log,args=(self.proc.stdout,self.lines),daemon=True)
        self.reader.start()
    def get(self,i,*,storage_failed=None,before_grant=None):
        """Reserve storage only for an actual transfer. A rejected reservation raises."""
        if not self._reading.acquire(blocking=False):
            raise RuntimeError('concurrent transfer request')
        try:
            if self._closed or self._aborted or self.proc is None:
                raise RuntimeError('inactive transfer')
            try:
                return self._receive(i,storage_failed,before_grant)
            except BaseException:
                self._aborted=True
                _winapi.SetEvent(self.stop)
                raise
        finally:
            self._reading.release()
    def _receive(self,i,storage_failed,before_grant):
        if type(i) is not int or i!=self.last:raise RuntimeError('read out of order')
        limit=target_faces(self.sheets) or MAX_FACES
        deadline=clock()+TRANSFER_TIMEOUT
        # WaitAny chooses the first signalled handle. A published last slot
        # wins over process exit, and exit wins over a stale permit request.
        signals=[self.stop,self.full,self.proc._handle,self.request]
        granted=False
        while True:
            left=max(0,int((deadline-clock())*1000))
            result=_winapi.WaitForMultipleObjects(signals,False,left)
            if result==2:return None
            if result==_winapi.WAIT_TIMEOUT:raise TimeoutError('Transfer timed out')
            if result==0:raise RuntimeError('transfer stopped')
            if i>=limit:raise RuntimeError('unexpected extra transfer')
            if result==1 and granted:break
            if result!=3 or granted:raise RuntimeError('unexpected transfer signal')
            # A request is issued only for an actual next face. EOF never
            # grants an extra permit, including in feeder-empty mode.
            if clock()>=deadline:raise TimeoutError('Transfer timed out')
            # Storage may have failed while waiting for the driver's request.
            if storage_failed is not None and storage_failed.is_set():
                raise RuntimeError('Storage stopped before transfer')
            if before_grant is not None:
                before_grant()
                # The bounded reservation can itself overlap shutdown or
                # an asynchronous write failure. Do not signal a stale permit.
                if self._closed or self.proc.poll() is not None:
                    raise RuntimeError('Transfer stopped during reservation')
                if storage_failed is not None and storage_failed.is_set():
                    raise RuntimeError('Storage stopped before transfer')
            _winapi.SetEvent(self.permit)
            granted=True
            # Request and reservation time do not consume the transfer timeout.
            deadline=clock()+TRANSFER_TIMEOUT
        offset=(i%N)*SLOT
        seq,length,ts0,ts1,ts2=struct.unpack_from('<iiqqq',self.area,offset)
        if seq!=i+1 or not 54<length<=SLOT-50 or not 0<ts0<=ts1<=ts2:raise RuntimeError('invalid shared memory header')
        # Returning the slot only allows a request, never a TWAIN transfer.
        data=self.area[offset+50:offset+50+length]
        if not k.ReleaseSemaphore(self.empty,1,None):raise c.WinError(c.get_last_error())
        self.last+=1
        return data,(ts0,ts1,ts2)
    def _dispose(self):
        self.area.close()
        for handle in self._handles:_winapi.CloseHandle(handle)
    def close(self):
        with self._closing:
            if self._closed:return
            self._closed=True
            # Wake the bridge (and a waiting get) before waiting for cleanup.
            _winapi.SetEvent(self.stop)
            with self._reading:
                try:
                    if self.proc is not None:
                        code=self.proc.wait(timeout=45)
                        self.reader.join(timeout=5)
                        if self.reader.is_alive():raise TimeoutError('Missing driver log end')
                        if not self._aborted:self.returncode=code
                finally:
                    self._dispose()
    def measure(self,live):
        # Match the bridge's ordered transcript to both the requested plan and
        # the number actually drained from shared memory, including blank faces.
        target=target_faces(self.sheets)
        total=self.last
        if (live is not True or self.returncode!=0 or not 2<=total<=MAX_FACES
                or total%2 or target is not None and total!=target):
            raise RuntimeError('incomplete source')
        lines=self.lines
        end=4+3*total
        tail=['FeederLoaded 0','Close 0'] if target is None else ['Close 0']
        if (len(lines)!=end+2+len(tail) or lines[:2]!=['Open 0',f'XferCount {target or -1}']
                or lines[3]!='enable 0' or lines[end]!='disable 0' or lines[end+2:]!=tail):
            raise RuntimeError('TWAIN completion check failed')
        stamp=re.fullmatch(r'CLOCK ([1-9][0-9]{0,18}) ([1-9][0-9]{0,18}) (\S+)',lines[2])
        disabled=re.fullmatch(r'disabled_ms=([0-9]{1,19})',lines[end+1])
        if not stamp or not disabled:
            raise RuntimeError('missing source clock')
        q,hz,utc=stamp.groups()
        rows=[]
        previous=0
        for n in range(1,total+1):
            index=4+3*(n-1)
            timing=re.fullmatch(r'TIMING ([1-9][0-9]{0,3}) ([0-9]{1,19}) ([0-9]{1,19}) ([0-9]{1,19})',
                                lines[index+1])
            pending=re.fullmatch(r'EndXfer 0 count=(0|[1-9][0-9]{0,4})',lines[index+2])
            if lines[index]!='xfer=6' or not timing or not pending:
                raise RuntimeError('invalid transfer evidence')
            seq,begin,received,saved=map(int,timing.groups())
            count=int(pending[1])
            # 0xffff means unknown. It never proves the end of a batch.
            if (seq!=n or not previous<=begin<=received<=saved
                    or (count!=65535 and count>total-n) or (count==0)!=(n==total)):
                raise RuntimeError('inconsistent transfer evidence')
            rows.append([seq,begin,received,saved])
            previous=saved
        if int(disabled[1])<previous:
            raise RuntimeError('invalid disable time')
        result=dict(start=int(q)/int(hz),hz=int(hz),utc=utc,transfers=rows,
                    last_transfer_sec=previous/1000,closed=True,pending=0,
                    disabled_sec=int(disabled[1])/1000)
        if target is None:
            result['feeder_empty']=True
        return result
