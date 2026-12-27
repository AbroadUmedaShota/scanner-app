"""Local duplex results. References the actual PNGs, without copying them."""
from html import escape
import storage
from channel import key_for
from scan_plan import plan_from, target_faces
from side_check import LABELS,ADVISORY

STYLE="""
*{box-sizing:border-box}body{margin:0;background:#f2f6f6;color:#173442;font:15px/1.72 "Yu Gothic UI",Meiryo,sans-serif;font-variant-numeric:tabular-nums}
main{max-width:1060px;margin:auto;padding:25px 24px 44px}header,nav,.row{display:flex;gap:8px 20px;flex-wrap:wrap;align-items:center;justify-content:space-between}
header{padding-bottom:12px;border-bottom:2px solid #173442;font-size:13px}h1{font-size:clamp(23px,3.1vw,34px);line-height:1.35;text-wrap:balance;margin:22px 0 9px}h2{font-size:19px;margin:0 0 10px}h3{font-size:16px;margin:0}
p{margin:7px 0}a{color:#005b74;text-underline-offset:3px}nav{justify-content:flex-start;margin-top:12px}a:focus-visible{outline:3px solid #af5b1b}
section{background:white;border:1px solid #d8e2e5;border-radius:12px;padding:20px;margin:18px 0;break-inside:avoid}
.warn{background:#fff1da;color:#883c08}.ok{color:#065c4d;background:#e2f4ea}.hold{color:#465b6a;background:#e7edf2}
.pill{display:inline-block;padding:3px 11px;font-size:13px;font-weight:650;border-radius:7px}
small,.fine,footer{color:#526978;font-size:13px}.focus{border-top:4px solid #bd621f}.focus p{max-width:880px}
.duo{display:grid;grid-template-columns:1fr 1fr;gap:18px;margin:15px 0 5px}
.face{border:1px solid #dce6e8;border-radius:9px;padding:13px;min-width:0}.face a{display:block}
.pics{display:flex;gap:10px;margin:10px 0;align-items:center}.pics>a{min-width:0;flex:1}.pics>a img{display:block;width:100%;height:auto}
.crop{background:#f3efe4;position:relative;overflow:hidden;aspect-ratio:220/420;flex:0 0 42%}.crop img{position:absolute;display:block;top:-428.5714%;width:750.9091%;max-width:none;height:auto}
.left img{left:0}.right img{right:0}
.wrap{overflow-x:auto}table{border-collapse:collapse;white-space:nowrap;width:100%;font-size:14px}th,td{text-align:left;padding:8px 9px;border-bottom:1px solid #d9e4e7}
th{font-size:13px;background:#f4f7f8;color:#4e6670}.flag{background:#fff8ec}td:last-child{text-align:right}
@media(max-width:770px){main{padding:15px 11px}.duo{grid-template-columns:1fr}section{padding:14px}td,th{padding:7px 8px}.face{padding:10px}}
"""
def format_sheets(ids):
    return '、'.join(str(i)+'枚目' for i in ids) if ids else 'なし'

def folio(s):
    return {'left':'左','right':'右','unknown':'不明'}.get(s.get('folio'),'不明')

def tilt(s):
    if not s.get('valid'):return '—'
    return f"{s['top_shift']:+.1f} / {s['bottom_shift']:+.1f}"

def render(dest,batch):
    check=batch['side_check']
    rows=check['pairs']
    faces={v['id']:v for v in batch['faces']}
    def status(p):
        k=p['status']
        cls='warn' if k in ADVISORY else 'ok' if k=='consistent' else 'hold'
        return f'<span class="pill {cls}">'+LABELS[k]+'</span>'
    def link(k,text):
        return (f'<a href="png/{k}.png">'+text+'</a>') if 'png_saved' in faces[k] else '未保存'
    def show_face(k,side):
        r=faces[k];signal=r.get('signal',{})
        if 'png_saved' not in r:return '<div class="face">画像は未保存です。</div>'
        src='png/'+k+'.png'
        mark=signal.get('folio','unknown')
        zoom=''
        if mark in ('left','right'):
            zoom=f'<div class="crop {mark}"><img src="{src}" alt="印刷番号付近の拡大"></div>'
        return f"""<div class="face"><h3>{side}　{r['n']}面目</h3>
        <div class="pics">{link(k,f'<img src="{src}" alt="補正後の紙面全体">')}{zoom}</div>
        <div class="row"><span>印刷番号の位置　{folio(signal)}</span>{link(k,k+'.png')}</div></div>"""
    listing=[];highlights=[]
    for p in rows:
        n=p['sheet'];first,last=p['sides']
        f,b=[faces[k].get('signal',{}) for k in p['sides']]
        advisory=p['status'] in ADVISORY
        listing.append(f"""<tr class="{'flag' if advisory else ''}"><td>{n}枚目</td><td>{status(p)}</td>
            <td>{folio(f)} → {folio(b)}</td><td>{tilt(f)}</td><td>{tilt(b)}</td>
            <td>{link(first,'表')}　{link(last,'裏')}</td></tr>""")
        if advisory:
            reasons='・'.join({'shape':'紙の輪郭','folio':'印刷番号の位置'}[k] for k in p['used']) or '紙の先端位置'
            event=next((e for e in check['events'] if e['sheet']==n),{})
            when=(f"給紙指示から{event['elapsed_s']:.2f}秒" if batch['mode']=='ScanTwenty' else f"再生開始から{event['elapsed_s']:.2f}秒") if 'elapsed_s' in event else ''
            highlights.append(f"""<section class="focus"><div class="row"><h2>{n}枚目　{status(p)}</h2><small>{when}</small></div>
            <p>判定に使った特徴は{reasons}です。前後の紙と同じ向きで、紙面と印刷番号をご確認ください。ファイルは取得順のままです。</p>
            <div class="duo">{show_face(first,'先に受信')}{show_face(last,'後に受信')}</div></section>""")
    scan=batch['mode']=='ScanTwenty'
    mode='実機スキャン' if scan else '保存画像による再生・給紙なし'
    if batch['mode']=='Synthetic':mode='合成試験・給紙なし'
    notes=[]
    drawings=[r['n'] for r in batch['faces'] if r.get('angle_method')=='illustration_rules']
    angle_review=[r['n'] for r in batch['faces'] if r.get('angle_review')]
    def face_numbers(numbers):
        return '、'.join(str(n)+'面目' for n in numbers)
    for group in batch['duplicate_content']:
        notes.append('同じ内容を別の面として保存対象にしました。要確認　'+face_numbers(group))
    if angle_review:notes.append('紙端で補正。図や文字の傾きを要確認　'+face_numbers(angle_review))
    for key,text in [('order_review','転送順の確認'),('uncertain','判定保留・不一致'),('missing','取得できなかった組')]:
        if check[key]:notes.append(text+'　'+format_sheets(check[key]))
    if check['failures']:notes.append('判定中に異常がありました。記録を確認してください。')
    duration=batch.get('enable_to_closed_and_saved_s')
    timing=f'{duration:.2f}秒' if duration is not None else '時間未確定'
    if batch['issues'] or check['missing'] or check['failures']:headline='検査未完了。取得記録を確認してください'
    elif check['alerts']:headline=format_sheets(check['alerts'])+'に表裏逆転の疑い'
    elif check['review_required'] or angle_review:headline='確認が必要な原稿があります'
    else:headline='表裏逆転の警告はありません'
    note_text='　｜　'.join(notes)
    inventory=[]
    sheets=plan_from(batch)
    plan='すべて読み取り' if sheets is None else f'{sheets}枚指定'
    total=batch.get('total_faces', target_faces(sheets)) or len(faces)
    for n in range(1,total+1):
        key=key_for(n-1)
        rec=faces.get(key,{})
        raw=(f'<a href="raw/{key}.bmp.zst">原画</a>' if 'raw_saved' in rec else '未確定')
        png=link(key,'補正画像') if rec else '未取得'
        inventory.append(f'<tr><td>{n}</td><td>{key}</td><td>{raw}</td><td>{png}</td></tr>')
    storage_summary=('全ファイル照合済み' if batch['transfer_and_write_complete'] else
                     '原画照合済み・補正結果は未確定' if batch['raw_complete'] else
                     '保存または取得終了が未確認。排紙と保存記録を照合し、再給紙しないでください。')
    quorum=check.get('quorum')
    if check.get('simulated'):
        criteria='デモ用の原稿を生成時の組み合わせで表示しています。'
    elif quorum is None:
        criteria='給紙終了を確認できていないため、束全体の多数決は保留しています。'
    else:
        criteria=f'同じ束の{quorum}枚以上で共通する紙の形と印刷番号の位置を、それぞれ基準にします。利用できる特徴が逆の組に警告を出します。特徴が足りないときは判定を保留します。'
    html=f"""<!doctype html><html lang="ja"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>表裏の確認｜{headline}</title>
    <style>{STYLE}</style></head><body><main><header><b>fi-6400　｜　原稿の表裏チェック</b><span>{mode}　・　{timing}</span></header>
    <h1>{headline}</h1><p>{plan}　・　受信 {len(faces)}面　・　{len(rows)}組を判定しました。表裏逆転の疑いは{len(check['alerts'])}組です。</p>
    {f'<p class="pill hold">{note_text}</p>' if note_text else ''}
    {f'<p class="fine">図や表の長い水平線で傾きを補正した面　{face_numbers(drawings)}</p>' if drawings else ''}
    {''.join(highlights)}
    <section><h2>取得した順に確認</h2><p class="fine">表は先に受信した面、裏は次に受信した面です。輪郭の数値は上辺・下辺をそれぞれ水平にしたときの中央の左右差（px）です。負は左寄り、正は右寄りを表します。</p>
    <div class="wrap"><table><thead><tr><th>原稿</th><th>判定</th><th>印刷番号の位置</th><th>表の輪郭</th><th>裏の輪郭</th><th>画像</th></tr></thead>
    <tbody>{''.join(listing)}</tbody></table></div></section>
    <section><h2>判定の読み方</h2><p>{criteria}</p>
    <p>本全体の向きや頁番号そのものは判定していません。全枚が同じ向きで裏返っている場合や、判別しづらい用紙では見逃すことがあります。警告で給紙を止めたり、画像を自動で入れ替えたりすることはありません。</p>
    <nav><a href="run.json">処理と判定の記録</a></nav></section>
    <section><h2>保存結果</h2><p>{storage_summary}</p>
    <p>原画は受信時のBMPを可逆圧縮したものです。表裏の名前は転送順からの推定です。</p>
    <div class="wrap"><table><thead><tr><th>面</th><th>面ID</th><th>原画</th><th>補正</th></tr></thead>
    <tbody>{''.join(inventory)}</tbody></table></div></section><footer>{escape(dest.name)}</footer></main></body></html>"""
    storage.atomic_bytes(dest / 'side-check.html', html.encode('utf8'))
