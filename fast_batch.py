"""Exactly one 40-side batch. No implicit scan, retry, unbounded spool or transfer outside this PC."""
import time
app_enter=time.perf_counter()
import argparse,datetime,hashlib,json,os,queue,shutil,threading,zlib
from pathlib import Path
from compression import zstd
from channel import LocalRing,HERE,key_for,BATCH,clock
from correction import correct,encode_png
from archive_source import RecordedSource
from side_check import SideCheck
from side_report import render,format_sheets
def dump(path,value):
    with path.open('x',encoding='utf8') as f:json.dump(value,f,indent=2,ensure_ascii=False)
def sha(data):return hashlib.sha256(data).hexdigest()
def crc(data):return '%08x'%zlib.crc32(data)
def profiles():
    return {p:sha((Path(os.environ['LOCALAPPDATA'])/'Fujitsu'/'iCube'/p).read_bytes())
            for p in ('FJIC4000.xml','fjictwinGui.ini')}
def run(mode,recording=None):
    live=mode=='ScanTwenty'
    if not live and mode!='Archive':raise ValueError('Supply a verified recording')
    if live and os.environ.get('FI_LOCAL_TWENTY')!='once':raise RuntimeError('Use fast_twenty.ps1 -ScanTwenty')
    if shutil.disk_usage(HERE).free<3*1024**3:raise RuntimeError('Not enough free space')
    if (mode=='Archive')!=bool(recording):raise ValueError('Select an archive for Archive mode only')
    archive=RecordedSource(recording) if recording else None
    dest=HERE/(('scan_' if live else 'replay_')+datetime.datetime.now().strftime('%Y%m%d_%H%M%S_%f'))
    dest.mkdir()
    (dest/'raw').mkdir()
    (dest/'png').mkdir()
    print(dest,flush=True)
    batch={'mode':mode,'directory':dest.name,'issues':[],'faces':[],'app_enter':app_enter}
    monitor=SideCheck(dest)
    if archive:batch['recorded_source']=archive.name
    if live:batch['profile_before']=profiles()
    dump(dest/'start.json',dict(mode=mode,run=dest.name,profile_before=batch.get('profile_before'),app_enter=app_enter))
    # Only this job's forty faces can be queued. The DIB ring is 6 x 64 MiB.
    # Archive in memory first; a single disk writer is independent of TWAIN and correction.
    jobs=queue.Queue(maxsize=BATCH)
    writes=queue.Queue(maxsize=BATCH*2)
    def error(step,n,ex):
        batch['issues'].append(dict(stage=step,face=n,exception=repr(ex)))
        print('REVIEW',step,n,repr(ex),flush=True)
    # Only waits on stable storage overlap. A single writer owns creation and writes.
    syncq=queue.Queue(maxsize=2*BATCH)
    batch['storage']='single writer + 4 flush waiters, fsync every image'
    def sync_worker():
        while True:
            task=syncq.get()
            if task is None:return
            r,tag,stream=task
            try:
                with stream:
                    r[tag+'_flush_start']=clock()
                    os.fsync(stream.fileno())
                r[tag+'_saved']=clock()
            except Exception as e:error('flush '+tag,r['id'],e)
    def writer():
        while True:
            item=writes.get()
            if item is None:return
            r,tag,blob=item
            stream=None
            try:
                path=dest/'raw'/(r['id']+'.bmp.zst') if tag=='raw' else dest/'png'/(r['id']+'.png')
                r[tag+'_write_start']=clock()
                stream=path.open('xb',buffering=0)
                v=memoryview(blob)
                while v:
                    size=stream.write(v)
                    if not size:raise IOError('short write')
                    v=v[size:]
                r[tag+'_written']=clock()
                r[tag+'_bytes']=len(blob)
                syncq.put((r,tag,stream))
                stream=None
            except Exception as e:error('save '+tag,r['id'],e)
            finally:
                if stream is not None:
                    try:stream.close()
                    except Exception as e:error('close '+tag,r['id'],e)
                item=v=blob=None
    sync_threads=[threading.Thread(target=sync_worker,name='sync-'+str(i)) for i in range(4)]
    def processor():
        while True:
            item=jobs.get()
            if item is None:return
            r,compressed=item
            try:
                r['processing_at']=clock()
                raw=zstd.decompress(compressed)
                if len(raw)!=r['bmp_bytes'] or crc(raw)!=r['bmp_crc']:raise ValueError('raw data mismatch')
                r['decoded_at']=clock()
                result,info=correct(raw)
                del raw
                r.update(info)
                r['corrected_at']=clock()
                r['pixel_crc']=crc(result)
                png=encode_png(result)
                r['encoded_at']=clock()
                writes.put((r,'png',png))
                del result,png
            except Exception as e:error('correct',r['id'],e)
            finally:
                item=None
                del compressed
    writer_thread=threading.Thread(target=writer,name='disk')
    process_thread=threading.Thread(target=processor,name='one-correction-worker')
    bridge=archive if archive else LocalRing()
    for t in sync_threads:t.start()
    writer_thread.start()
    process_thread.start()
    batch['source_launch']=clock()
    try:
        bridge.start(mode)
        for i in range(BATCH):
            obj=bridge.get(i)
            if obj is None:raise RuntimeError('Source closed before all 40 images')
            b,ticks=obj
            r=dict(n=i+1,id=key_for(i),ticks=ticks,received_at=clock(),bmp_bytes=len(b))
            batch['faces'].append(r)
            try:
                r['bmp_crc']=crc(b)
                packed=zstd.compress(b,level=-1)
                r['packed_at']=clock()
                writes.put((r,'raw',packed))
                jobs.put((r,packed))
                del packed
            except Exception as e:
                error('archive',r['id'],e)
                with (dest/'raw'/(r['id']+'.bmp')).open('xb') as f:f.write(b)
            try:
                # Work from the received bytes, independent of the correction queue and saved names.
                monitor.observe(r,b)
            except Exception as exc:
                monitor.failures.append(dict(face=i+1,reason=repr(exc)))
                print('【要確認】表裏判定を完了できませんでした。画像の保存は続行します。',i+1,flush=True)
            finally:
                del b,obj
    except Exception as e:error('source',len(batch['faces'])+1,e)
    finally:
        jobs.put(None)
        bridge.close()
        batch['source_closed']=clock()
        process_thread.join()
        writes.put(None)
        writer_thread.join()
        for t in sync_threads:syncq.put(None)
        for t in sync_threads:t.join()
        for rec in batch['faces']:
            for kind in ('raw','png'):
                if kind+'_saved' not in rec:error('missing durable '+kind,rec['id'],'Not confirmed')
        batch['workers_done']=clock()
        with (dest/'source.log').open('x',encoding='utf8') as f:f.write('\n'.join(bridge.lines)+'\n')
    batch['side_check']=monitor.summary()
    if live:
        batch['profile_after']=profiles()
        if batch['profile_before']!=batch['profile_after']:error('settings',0,'Profile changed')
    try:
        timing=bridge.measure(live)
        batch['source']=timing
        start=timing['start']
        for ev in monitor.events:
            ev['elapsed_s']=round(ev['at']-start,6)
        for v in batch['side_check']['pairs']:
            v['received_s']=round(v['completed_at']-start,6)
        batch['signal_total_s']=round(sum(f.get('signal_elapsed_s',0) for f in batch['faces']),6)
        if not batch['source_launch']<=start<=batch['faces'][0]['received_at']:raise ValueError('clock mismatch')
        if len(batch['faces'])!=BATCH:raise ValueError('short batch')
        faces=batch['faces']
        if len({f['bmp_crc'] for f in faces})!=BATCH:error('duplicate',0,'raw faces are not unique')
        if len({f.get('pixel_crc') for f in faces})!=BATCH:error('duplicate',0,'check corrected faces')
        if not batch['issues']:
            for i in range(0,BATCH,2):
                delta=max(abs(x-y) for x,y in zip(faces[i]['source_dims'],faces[i+1]['source_dims']))
                if delta>20:error('pair dimensions',i+1,delta)
            png=max(f['png_saved'] for f in faces)
            raw=max(f['raw_saved'] for f in faces)
            end=max(png,raw,batch['source_closed'])
            batch.update(enable_to_png_s=png-start,enable_to_archive_s=raw-start,enable_to_closed_and_saved_s=end-start,
                         app_to_all_s=end-app_enter,launch_to_all_s=end-batch['source_launch'],
                         max_slot_wait_s=None if archive else max((r['ticks'][1]-r['ticks'][0])/timing['hz'] for r in faces),
                         elapsed_per_side_s=[r['png_saved']-start for r in faces])
    except Exception as e:error('completion',0,e)
    batch['transfer_and_write_complete']=not batch['issues']
    batch['angle_review_faces']=[r['n'] for r in batch['faces'] if r.get('angle_review')]
    if batch['angle_review_faces']:
        print('【補正の確認】紙端を使用しました。図や文字の傾きを確認してください。対象面',batch['angle_review_faces'],flush=True)
    check=batch['side_check']
    check['review_required']=bool(check['review_required'] or batch['issues'])
    dump(dest/'run.json',batch)
    render(dest,batch)
    print('【表裏確認】逆転の疑い '+format_sheets(check['alerts'])+
          ' ／ 転送順の確認 '+format_sheets(check['order_review'])+
          ' ／ 保留・不一致 '+format_sheets(check['uncertain']),flush=True)
    print('Side report',dest/'side-check.html',flush=True)
    print(json.dumps({k:v for k,v in batch.items() if k.endswith('_s') or k=='issues'}),flush=True)
    print('Output',dest,flush=True)
    if batch['issues'] or monitor.failures:
        print('\n'.join(bridge.lines[-12:]),flush=True)
        raise SystemExit(2)

if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('mode',choices=['Archive','ScanTwenty'])
    p.add_argument('--recording',help='Local scan folder, for Archive mode only')
    args=p.parse_args()
    run(args.mode,args.recording)
