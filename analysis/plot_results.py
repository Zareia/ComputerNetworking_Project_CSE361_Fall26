"""Rebuild Team 19 figures and offline replay from existing RJDAP records.
Python 3.10+, standard library only. Reads data, never imports the project.
"""
import argparse, csv, hashlib, io, json, math, re, statistics, zipfile
from decimal import Decimal
from html import escape
from pathlib import Path
from collections import Counter

profiles = ['baseline','worker_crash','severe_loss','delayed_ack','app_loss']
names = ['Baseline','Worker crash','Network loss','Delayed ACKs','Application loss']
labels = ['No impairment','Worker 1 killed','10% netem','150 ms outbound','10% in software · extra']
types = ['WORKER_JOIN','JOIN_ACK','HEARTBEAT','TASK_DISPATCH','TASK_RESULT','ACK_RESULT','SHUTDOWN']
fields = ['total_completion_time_ms','reassigned_task_count','duplicate_results_dropped','worker_idle_time_ms_mean','dispatch_retransmissions','result_retransmissions']
def require(b,msg):
    if not b: raise ValueError(msg)
def read_records(source):
    if source.is_file():
        zipped = zipfile.ZipFile(source)
        prefix, = [s[:-len('baseline/summary.csv')] for s in zipped.namelist() if s.endswith('/results/baseline/summary.csv') or s=='results/baseline/summary.csv']
        require(len(zipped.comment)==40 and re.fullmatch(b'[a-f0-9]+',zipped.comment),'expected a GitHub snapshot ZIP with commit ID')
        revision = zipped.comment.decode()
        def read(rel):
            item=zipped.getinfo(prefix+rel)
            require(item.file_size<4000000 and not item.flag_bits&1,rel)
            return zipped.read(item).decode('utf-8-sig')
    else:
        root=source.resolve(strict=True)
        def read(rel):
            p=(root/rel).resolve(strict=True)
            require(root in p.parents and p.is_file() and p.stat().st_size<4000000,rel)
            return p.read_text(encoding='utf-8-sig')
        revision='local records'
    allruns=[];stats=[];manifest={}
    def rows(rel):
        s=read(rel)
        manifest[rel]=hashlib.sha256(s.encode()).hexdigest()
        return list(csv.DictReader(io.StringIO(s)))
    for idx,profile in enumerate(profiles):
        summary=rows(profile+'/summary.csv')
        require(len(summary)==5,'Expected five runs for '+profile)
        stored={r['metric']:r for r in rows(profile+'/summary_stats.csv')}
        ss=[]
        for field in fields:
            values=[float(r[field]) for r in summary]
            require(all(math.isfinite(x) and 0<=x<1e7 for x in values),field)
            triple=[min(values),statistics.median(values),max(values)]
            require(triple==[float(stored[field][k]) for k in ('min','median','max')],profile+' summary mismatch '+field)
            ss.append(triple)
        stats.append(ss)
        runs=[]
        for num,row in enumerate(summary,1):
            require(int(row['run'])==num and int(row['tasks_completed'])==int(row['tasks_total'])==1000 and int(row['wrong_results'])==0,'Unexpected run size or outcome')
            seed=int(row['seed'])
            folder=f'{profile}/run_{num}/'
            server,=rows(folder+'server_metrics.csv')
            for k in fields[:3]+fields[4:5]:
                require(float(server[k])==float(row[k]),folder+k)
            raw=rows(folder+'server_packets.csv')
            zero=Decimal(raw[0]['timestamp'])
            records=[];first={};last={};moved=set();dups=0;offset=-1
            for r in raw:
                tick=int((Decimal(r['timestamp'])-zero)*1000000)
                typ=types.index(r['message_type'])
                w,t,a,n=[int(r[k]) for k in ('worker_id','task_id','attempt_number','payload_length')]
                direction=['RECV','SEND','DROP'].index(r['direction'])
                require(offset<=tick<=3600000000 and 1<=w<=4 and 0<=n<=512 and 0<=a<=65535 and 0<=t<=1000,folder+' packet')
                offset=tick
                if typ==3 and direction==1:
                    if last.get(t,w)!=w:moved.add(t)
                    last[t]=w
                if typ==4 and direction==0:
                    if t in first:dups+=1
                    first.setdefault(t,w)
                records.append([tick,typ,w,t,a,n,direction])
            require(set(first)==set(range(1,1001)) and dups==int(row[fields[2]]) and len(moved)==int(row[fields[1]]),folder+' result counts')
            counts=[list(first.values()).count(i) for i in range(1,5)]
            runs.append(dict(seed=seed,values=[float(row[f]) for f in fields],counts=counts,events=records))
        allruns.append(runs)
    if source.is_file():zipped.close()
    return dict(names=names,labels=labels,profiles=profiles,revision=revision,types=types,stats=stats,runs=allruns),manifest

# Single drawing model for selectable vector PDF and self-contained SVG.
ink='#102f40'; sub='#476271'; faint='#d9e4e8'; bg='#f2f7f8'
colors=['#126960','#c96331','#375db6','#7b53ad','#607989']
wc=['#155a67','#238a82','#4969ba','#9a5bad']
def rgb(c):return ' '.join(f'{int(c[j:j+2],16)/255:.4f}' for j in (1,3,5))
def textwidth(s,bold):
    digits='ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz'
    vals=([722,722,722,722,667,611,778,722,278,556,722,611,833,722,778,667,778,722,667,611,722,667,944,667,667,611,556,611,556,611,556,333,611,611,278,278,556,278,889,611,611,611,611,389,556,333,611,556,778,556,556,500] if bold else [667,667,722,722,667,611,778,722,278,500,667,556,833,722,778,667,778,722,667,611,722,667,944,667,667,611,556,556,500,556,556,278,556,556,222,222,500,222,833,556,556,556,556,333,500,278,556,500,722,500,500,500])
    widths=dict(zip(digits,vals));widths.update(dict.fromkeys(' .,·:/',278));widths.update({'%':889,'–':556,'-':333,'(':333,')':333})
    return sum(widths.get(c,556) for c in s)/1000
class Page:
    def __init__(self,num,title,caption):
        self.svg=[f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1100 650" width="1100" height="650" role="img"><title>{escape(title)}</title><desc>{escape(caption)}</desc>']
        self.pdf=[]
        self.box(0,0,1100,650,'#ffffff')
        self.box(44,38,7,16,colors[0])
        self.txt(62,52,f'RJDAP   /   TEAM 19                                      FIGURE  {num:02d}',15,colors[0],True)
        self.txt(1056,52,'5 runs per profile   ·   1,000 tasks per run',16,sub,False,'end')
        self.txt(44,105,title,38,ink,True)
        self.txt(44,140,caption,19,sub)
    def box(self,x,y,w,h,c):
        if w<=0:return
        self.svg.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" fill="{c}"/>')
        self.pdf.append(f'{rgb(c)} rg {x} {650-y-h} {w} {h} re f')
    def txt(self,x,y,s,size=18,c=ink,b=False,anchor='start'):
        s=str(s)
        self.svg.append(f'<text x="{x}" y="{y}" text-anchor="{anchor}" font-family="Arial, Helvetica, sans-serif" font-size="{size}" font-weight="{700 if b else 400}" fill="{c}">{escape(s)}</text>')
        left=x-textwidth(s,b)*size*{'start':0,'middle':.5,'end':1}[anchor]
        hx=s.encode('cp1252').hex()
        self.pdf.append(f'BT /F{2 if b else 1} {size} Tf {rgb(c)} rg {left:.2f} {650-y} Td <{hx}> Tj ET')
    def finish(self,note,revision):
        self.box(44,553,1012,1,faint)
        self.txt(44,585,note,17,ink,True)
        self.txt(44,620,'Source: Team 19   /   results/   /   '+revision[:12],15,sub)
        self.txt(1056,620,'CSE361    ·    Fall 2026',15,sub,False,'end')
        self.svg.append('</svg>')
def pdf(pages):
    objects=['<< /Type /Catalog /Pages 2 0 R >>','<< /Type /Pages /Kids ['+' '.join(f'{5+2*i} 0 R' for i in range(len(pages)))+f'] /Count {len(pages)} >>']
    for name in ['Helvetica','Helvetica-Bold']:
        objects.append(f'<< /Type /Font /Subtype /Type1 /BaseFont /{name} /Encoding /WinAnsiEncoding >>')
    for p in pages:
        objects.append(f'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 1100 650] /Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> /Contents {len(objects)+2} 0 R >>')
        s='\n'.join(p.pdf)+'\n'
        objects.append(f'<< /Length {len(s)} >>\nstream\n{s}endstream')
    out='%PDF-1.4\n';xref='0000000000 65535 f \n'
    for i,o in enumerate(objects,1):
        xref+=f'{len(out):010d} 00000 n \n';out+=f'{i} 0 obj\n{o}\nendobj\n'
    return (out+f'xref\n0 {len(objects)+1}\n'+xref+f'trailer\n<< /Size {len(objects)+1} /Root 1 0 R >>\nstartxref\n{len(out)}\n%%EOF\n').encode('ascii')

def plots(data,folder):
    folder.mkdir()
    pages={}
    spec=[
        ('01-completion','Queue completion time',0,'seconds',1000,4,5,'Times start at dispatch. Registration and shutdown are excluded.'),
        ('02-reassignments','Tasks reassigned to another worker',1,'tasks',1,0,2,'Transfers were checked against changes of worker ID in the dispatch records.'),
        ('03-duplicates','Duplicate results suppressed',2,'results',1,0,5,'Counts refer to repeated results at the server. They do not count repeated computations.'),
        ('04-idle','Mean worker idle time',3,'seconds',1000,4,5,'The crash mean covers three survivors. Other profiles include all four workers.')]
    for ix,(fn,title,m,unit,div,digits,ticks,note) in enumerate(spec,1):
        p=Page(ix,title,'Bars show medians. The thin lines span the minimum and maximum. Values are in '+unit+'.')
        pages[fn]=p
        values=[[v/div for v in stat[m]] for stat in data['stats']]
        peak=max(r[2] for r in values)
        top=max([20,2,125,20][m],math.ceil(peak/ticks)*ticks)
        x=lambda v:246+475*v/top
        for j in range(ticks+1):
            xx=x(top*j/ticks)
            p.box(xx,199,1,334,faint)
            p.txt(xx,188,f'{top*j/ticks:g}',15,sub,False,'middle')
        for col,head in zip([829,943,1056],['MIN','MEDIAN','MAX']):
            p.txt(col,188,head,14,sub,True,'end')
        for i,(lo,med,hi) in enumerate(values):
            y=229+i*68
            p.txt(44,y-1,names[i],19,ink,True);p.txt(44,y+19,labels[i],15,sub)
            p.box(x(0),y-10,x(med)-x(0),21,colors[i])
            if med==0:p.box(x(0)-2,y-9,4,19,colors[i])
            if lo!=hi:
                p.box(x(lo),y-1,x(hi)-x(lo),3,ink)
                for k in (lo,hi):p.box(x(k)-1,y-9,2,19,ink)
            for j,v in enumerate((lo,med,hi)):
                p.txt([829,943,1056][j],y+6,f'{v:.{digits}f}',18,colors[i] if j==1 else ink,j==1,'end')
        p.finish(note,data['revision'])
    p=Page(5,'Network loss and task reassignment','The two recorded network settings are compared directly. Each column represents five runs.')
    pages['05-loss-vs-reassignment']=p
    for k,(m,title) in enumerate([(1,'Tasks reassigned'),(2,'Duplicate results suppressed')]):
        off=44+520*k
        p.box(off,172,492,354,bg);p.txt(off+22,209,title,21,ink,True)
        limit=max([2,150][k],max(data['stats'][i][m][2] for i in [0,2]))
        for step in range(3):
            yy=425-step*85
            p.box(off+63,yy,401,1,faint)
            p.txt(off+52,yy+5,f'{step*limit/2:g}',15,sub,False,'end')
        for j,i in enumerate([0,2]):
            xx=off+155+j*204
            lo,v,hi=data['stats'][i][m]
            y=lambda n:425-n/limit*170
            p.box(xx-48,y(v),96,425-y(v),colors[i])
            p.box(xx-48,y(v)-3,96,3,colors[i])
            if lo!=hi:
                p.box(xx-1,y(hi),2,y(lo)-y(hi),ink)
                for val in [lo,hi]:p.box(xx-11,y(val)-1,22,2,ink)
            p.txt(xx,y(hi)-14,f'{v:g}',24,ink,True,'middle')
            p.txt(xx,461,['0% baseline','10% netem'][j],18,ink,True,'middle')
            p.txt(xx,490,f'Range  {lo:g} – {hi:g}',16,sub,False,'middle')
    p.finish('Labels show medians. The comparison excludes application drops, delay and deliberate worker failure.',data['revision'])
    p=Page(6,'Task distribution across workers','Each bar totals 5,000 first results across five runs. Segment labels give each worker’s share.')
    pages['06-worker-distribution']=p
    for j in range(4):
        xx=237+202*j
        p.box(xx,177,15,15,wc[j]);p.txt(xx+24,191,f'Worker {j+1}',17,ink,True)
    for i,runs in enumerate(data['runs']):
        y=236+64*i
        p.txt(44,y-1,names[i],19,ink,True);p.txt(44,y+19,labels[i],15,sub)
        left=236
        for j in range(4):
            n=sum(r['counts'][j] for r in runs);width=820*n/5000
            p.box(left,y-19,width-1,39,wc[j])
            p.txt(left+width/2,y+7,f'{n/50:.1f}%',17,'#ffffff',True,'middle')
            left+=width
    p.finish('Server logs retain results accepted before Worker 1 was killed. Percentages are rounded independently.',data['revision'])
    for name,p in pages.items():(folder/(name+'.svg')).write_text('\n'.join(p.svg),encoding='utf-8')
    (folder/'Team19-graphs.pdf').write_bytes(pdf(list(pages.values())))
    return {name:'\n'.join(p.svg) for name,p in pages.items()}

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source',type=Path,help='Project results directory or GitHub snapshot ZIP')
    parser.add_argument('output',type=Path,help='New output folder')
    parser.add_argument('--graphs-only',action='store_true')
    args=parser.parse_args()
    data,manifest=read_records(args.source)
    out=args.output
    out.mkdir(exist_ok=False)
    figures=plots(data,out/'graphs')
    with (out/'runs.csv').open('x',newline='',encoding='utf-8') as f:
        w=csv.writer(f,lineterminator='\n');w.writerow(['profile','run','seed',*fields,*[f'accepted_worker_{i}' for i in range(1,5)]])
        for i,runs in enumerate(data['runs']):
            for n,r in enumerate(runs,1):w.writerow([profiles[i],n,r['seed'],*r['values'],*r['counts']])
    with (out/'statistics.csv').open('x',newline='',encoding='utf-8') as f:
        w=csv.writer(f,lineterminator='\n');w.writerow(['profile','metric','min','median','max','runs'])
        for i,ss in enumerate(data['stats']):
            for k,triple in enumerate(ss):w.writerow([profiles[i],fields[k],*triple,5])
    (out/'sources.json').write_text(json.dumps(dict(revision=data['revision'],sha256_utf8=manifest),indent=2))
    if not args.graphs_only:
        template=Path(__file__).with_name('explorer.template.html').read_text(encoding='utf-8')
        data['figures']=figures
        encoded=json.dumps(data,separators=(',',':'),allow_nan=False).replace('<',r'\u003c')
        (out/'RJDAP.html').write_text(template.replace('DATA_PLACEHOLDER',encoded),encoding='utf-8')
    print('Saved',out,'from',len(manifest),'input files')
if __name__=='__main__':main()
