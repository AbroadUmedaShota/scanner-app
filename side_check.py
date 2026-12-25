"""Online duplex checks. Pair evidence only; never mutate, suppress or reorder an image."""
from collections import Counter
import json
from time import perf_counter
from side_signal import extract

LABELS={'consistent':'傾向一致','suspected_flip':'表裏逆転の疑い','uncertain':'判定保留',
        'order_review':'転送順を要確認','conflict':'輪郭と印刷番号が不一致','incomplete':'未取得・処理中断'}
ADVISORY=('suspected_flip','order_review','conflict')
VERSION='1.0'
# A 20-sheet load needs eleven votes. Once reached, the remaining sheets cannot reverse the result.
QUORUM=11

def direction(s):
    if not s['valid']:return 0
    t,b=s['top_shift'],s['bottom_shift']
    if t*b<=0 or min(abs(t),abs(b))<3 or abs(t+b)<12:return 0
    return 1 if t>0 else -1

def evidence(front,back):
    f,b=front['signal'],back['signal']
    out={'sheet':back['n']//2,'sides':[front['id'],back['id']],
         'shape':0,'folio':0,'gap':None,'channel':'unknown',
         'completed_at':back['received_at']}
    if not f['valid'] or not b['valid']:return out
    gap=round(b['top_y']-f['top_y'],3)
    out['gap']=gap
    # The two overscan origins are expected to be vertically offset.
    if -110<=gap<=-20:
        out['channel']='reversed'
        return out
    if not 20<=gap<=110:return out
    out['channel']='expected'
    x,y=direction(f),direction(b)
    if x and y==-x:out['shape']=x
    out['folio']={('left','right'):-1,('right','left'):1}.get((f['folio'],b['folio']),0)
    return out

def vote(pairs,key):
    votes=Counter(p[key] for p in pairs if p['channel']=='expected' and p[key])
    return next((sign for sign in (-1,1) if votes[sign]>=QUORUM),0)

def evaluate(pairs):
    refs={key:vote(pairs,key) for key in ('shape','folio')}
    decisions=[]
    for p in pairs:
        used=[key for key in refs if refs[key] and p[key]]
        matched=[p[key]==refs[key] for key in used]
        if p['channel']=='reversed':status='order_review'
        elif not matched:status='uncertain'
        elif all(matched):status='consistent'
        elif any(matched):status='conflict'
        else:status='suspected_flip'
        decisions.append(dict(p,status=status,used=used))
    return refs,decisions

def message(e):
    i=e['sheet']
    if e['status']=='suspected_flip':
        action='排紙を前後の原稿と同じ向きで確認してください。'
    elif e['status']=='order_review':
        action='先端位置が通常と逆です。表裏の受信順を確認してください。'
    else:
        action='印刷番号と原稿の向きを確認してください。'
    return f"【警告】{i}枚目（{i*2-1}・{i*2}面目）{LABELS[e['status']]}。{action} 取得順のまま保存します。"

class SideCheck:
    def __init__(self,folder,emit=None):
        self.folder=folder
        self.pairs=[]
        self.events=[]
        self.failures=[]
        self.front=None
        self.emit=emit or (lambda msg:print(msg,flush=True))
        self.warned={}
        self.checked_at=None

    def observe(self,r,raw):
        t=perf_counter()
        try:
            r['signal']=extract(raw)
        except Exception as exc:
            # A failed check must never drop the received side or hide the problem.
            r['signal']=dict(valid=False,reason='extraction_failed',top_shift=None,bottom_shift=None,top_y=None,folio='unknown')
            self.failures.append({'face':r['n'],'reason':repr(exc)})
        r['signal_elapsed_s']=round(perf_counter()-t,6)
        self.add(r)

    def add(self,r):
        if r['n']%2:
            self.front=r
            return
        if not self.front or self.front['n']!=r['n']-1:
            raise ValueError('Missing paired front')
        pair=evidence(self.front,r)
        self.front=None
        self.pairs.append(pair)
        refs,rows=evaluate(self.pairs)
        for p in rows:
            sheet,status=p['sheet'],p['status']
            prev=self.warned.get(sheet)
            if status not in ADVISORY or prev==status:continue
            self.warned[sheet]=status
            # A late second reference can qualify a previous one-signal warning.
            event=dict(sheet=sheet,faces=[2*sheet-1,2*sheet],status=status,
                       after_face=r['n'],at=perf_counter(),used=p['used'],
                       reference=refs,previous=prev,notice=message(p))
            self.events.append(event)
            self.emit(event['notice'])
            try:
                with (self.folder/'side_events.jsonl').open('a',encoding='utf8') as f:
                    f.write(json.dumps(event,ensure_ascii=False)+'\n')
            except OSError as exc:
                self.failures.append({'face':r['n'],'reason':repr(exc)})
                self.emit('【要確認】警告ログに書き込めません。実行結果を確認してください。')
        self.checked_at=perf_counter()

    def summary(self):
        refs,rows=evaluate(self.pairs)
        missing=sorted(set(range(1,21))-{p['sheet'] for p in rows})
        return dict(version=VERSION,reference=refs,quorum=QUORUM,
                    pairs=rows,events=self.events,failures=self.failures,
                    alerts=[p['sheet'] for p in rows if p['status']=='suspected_flip'],
                    order_review=[p['sheet'] for p in rows if p['status']=='order_review'],
                    uncertain=[p['sheet'] for p in rows if p['status'] in ('uncertain','conflict')],
                    missing=missing,review_required=bool(self.failures or missing or any(p['status']!='consistent' for p in rows)),
                    last_check=self.checked_at)
