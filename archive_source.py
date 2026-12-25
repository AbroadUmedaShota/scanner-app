"""Feed an earlier local raw archive to the normal batch pipeline. No device calls."""
import json
import re
import time
import math
import zlib
from compression import zstd
from datetime import datetime, timezone
from channel import BATCH, HERE, clock, key_for

class RecordedSource:
    def __init__(self,name):
        if not re.fullmatch(r'scan_\d{8}_\d{6}_\d{6}',name):
            raise ValueError('Select a scan_... folder name next to the application')
        self.folder=(HERE/name).resolve(strict=True)
        if self.folder.parent!=HERE or self.folder.name!=name:
            raise ValueError('Use an original local scan folder')
        self.name=name
        manifest=self.folder/'run.json'
        raw=self.folder/'raw'
        if manifest.resolve().parent!=self.folder or raw.resolve().parent!=self.folder:
            raise ValueError('Unexpected archive path')
        data=json.loads(manifest.read_text('utf-8'))
        if data['mode']!='ScanTwenty' or data.get('directory')!=name or len(data['faces'])!=BATCH:
            raise ValueError('A complete physical acquisition is required')
        # A correction failure does not invalidate the ordered originals. Only
        # allow recovery after a verified TWAIN close and forty durable BMPs.
        if not data['transfer_and_write_complete']:
            log=self.folder/'source.log'
            if (not data.get('issues') or any(e.get('stage')!='correct' for e in data['issues'])
                or log.resolve(strict=True).parent!=self.folder
                or data['profile_before']!=data['profile_after']):
                raise ValueError('Unresolved capture or storage failure')
            lines=log.read_text('utf8').splitlines()
            ends=[s for s in lines if s.startswith('EndXfer ')]
            if (lines.count('xfer=6')!=BATCH or len(ends)!=BATCH or
                not all(s.startswith('EndXfer 0 ') for s in ends) or ends[-1]!='EndXfer 0 count=0'
                or any(lines.count(s)!=1 for s in ('enable 0','disable 0','Open 0','Close 0'))
                or any(not f.get('raw_saved') for f in data['faces'])):
                raise ValueError('Incomplete transfer. No replay possible')
        if len({row['bmp_crc'] for row in data['faces']})!=BATCH:
            raise ValueError('Check duplicates before replay')
        times=data['source']['transfers']
        if len(times)!=BATCH:raise ValueError('Bad transfer count')
        self.rows=[]
        last=0.
        for i,(v,t) in enumerate(zip(data['faces'],times)):
            path=raw/(key_for(i)+'.bmp.zst')
            if v['id']!=key_for(i) or v['n']!=i+1 or t[0]!=i+1 or path.resolve(strict=True).parent!=raw.resolve():
                raise ValueError('Invalid raw archive or ordering')
            if v['bmp_bytes']!=60023862 or not 0<path.stat().st_size==v['raw_bytes']<70000000:
                raise ValueError('Unexpected input size')
            sec=t[3]/1000.
            if not math.isfinite(sec) or not last<=sec<=600:raise ValueError('Invalid recorded timing')
            self.rows.append((path,v['bmp_crc'],sec))
            last=sec
        self.lines=[]
        self.transfers=[]
        self.started=None

    def start(self,mode):
        if mode!='Archive' or self.started is not None:raise ValueError('Replay only')
        self.started=clock()
        self.utc=datetime.now(timezone.utc).isoformat()
        self.lines.append('SAVED ARCHIVE / NO SCANNER / '+self.name)
        print('REPLAY ONLY',self.name,'recorded transfer times, no feed',flush=True)

    def get(self,i):
        if i!=len(self.transfers):raise ValueError('Out of order')
        path,expected,due=self.rows[i]
        before=clock()
        b=zstd.decompress(path.read_bytes())
        if len(b)!=60023862 or '%08x'%zlib.crc32(b)!=expected:
            raise ValueError('Archived original differs from the capture record')
        decoded=clock()
        remaining=self.started+due-decoded
        if remaining>0:time.sleep(remaining)
        now=clock()
        row=[i+1,*[round((t-self.started)*1000) for t in (before,decoded,now)]]
        self.transfers.append(row)
        self.lines.append('REPLAY '+' '.join(str(x) for x in row))
        return b,tuple(round(t*1e9) for t in (before,decoded,now))

    def close(self):
        self.lines.append('REPLAY_END '+str(len(self.transfers)))

    def measure(self,live):
        if live or len(self.transfers)!=BATCH:raise ValueError('Incomplete archive replay')
        return dict(start=self.started,hz=10**9,utc=self.utc,transfers=self.transfers,disabled_sec=None,
                    last_transfer_sec=self.transfers[-1][3]/1000,recorded_pacing_s=self.rows[-1][2],
                    physical_scan=False,archive=self.name)
