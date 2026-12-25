"""Run the unchanged Team 19 application as supervised children. Python 3.10+."""
import collections, csv, hashlib, heapq, hmac, ipaddress, json, os, random
import secrets, select, socket, struct, subprocess, sys, tempfile, threading, time, zlib
from pathlib import Path

ROOT=Path(__file__).resolve().parent
RUNS=ROOT/'runs'
LO='127.0.0.1'
CLOCK=time.monotonic
CASES=('baseline','crash','loss','delay','reorder','external')
TYPES=('JOIN','JOIN_ACK','HEARTBEAT','DISPATCH','RESULT','ACK','SHUTDOWN')
HEADER=struct.Struct('!BBIHHHI')
PIN='ba1464b8736cca8ec4498bd1aa4c20edcacb2573'
class Cancel(Exception):pass
def check(ok,message):
    if not ok:raise ValueError(message)
def local_ip(value):
    ip=ipaddress.IPv4Address(str(value))
    check(str(ip)==LO or any(ip in ipaddress.ip_network(s) for s in ('10.0.0.0/8','172.16.0.0/12','192.168.0.0/16')), 'Use a private IPv4 address or 127.0.0.1')
    check(int(ip)%256 not in (0,255),'Use a unicast host address')
    return str(ip)
def number(value,lo,hi):
    check(type(value)==int and lo<=value<=hi,'Invalid number')
    return value
def config(body):
    mode=body['mode'];case=body.get('case','baseline')
    check(mode in ('local','host','node') and case in CASES,'Unknown mode or scenario')
    check(case!='external' or mode!='local','External profile requires LAN mode')
    c=dict(mode=mode,case=case,seed=number(body.get('seed',1),1,9999),
           compute=number(body.get('compute',5),1,40),port=number(body.get('port',47319),1024,65535))
    if mode!='local':
        c['ip']=local_ip(body['ip'])
        if mode=='node':
            c['host']=local_ip(body['host'])
            check((c['ip']==LO)==(c['host']==LO),'Use matching loopback or LAN addresses')
            ids=body['ids']
            check(type(ids)==list and 1<=len(ids)<=4 and len(set(ids))==len(ids),'Select distinct worker IDs')
            c['ids']=sorted(number(i,1,4) for i in ids)
            check(len(body['key'])==32 and len(bytes.fromhex(body['key']))==16,'Pairing code must have 32 hexadecimal characters')
    return c

def wire(raw):
    check(16<=len(raw)<=528,'Frame size is invalid')
    version,kind,t,w,a,n,crc=HEADER.unpack_from(raw)
    payload=raw[16:]
    check(version==1 and kind<7 and 1<=w<=4 and n==len(payload) and zlib.crc32(payload)==crc,'Invalid application header or CRC')
    return kind,t,w,a,payload

# Authenticated LAN envelopes. Each local endpoint is always a raw RJDAP UDP socket.
# Sequence windows accept reordering and discard repeated network envelopes.
class Channel:
    def __init__(self,key,host):
        self.key=key
        self.side=int(host)
        self.tx=0
        self.seen={}
    def seal(self,w,op,payload=b''):
        self.tx+=1
        data=struct.pack('!4sBBcQ',b'RJ19',self.side,w,op,self.tx)+payload
        return data+hmac.digest(self.key,data,'sha256')[:16]
    def open(self,data,addr):
        if not 31<=len(data)<=559:return
        msg,tag=data[:-16],data[-16:]
        if not hmac.compare_digest(tag,hmac.digest(self.key,msg,'sha256')[:16]):return
        magic,side,w,op,seq=struct.unpack_from('!4sBBcQ',msg)
        if magic!=b'RJ19' or side!=1-self.side or w not in range(1,5):return
        if (w,addr) not in self.seen and len(self.seen)>=12:return
        high,bits=self.seen.get((w,addr),(0,0))
        if seq+4096<=high:return
        if seq>high:
            bits=(bits<<min(4096,seq-high))&((1<<4096)-1); high=seq
        bit=1<<(high-seq)
        if bits&bit:return
        self.seen[w,addr]=(high,bits|bit)
        return w,op,msg[15:]

def metrics(file):
    with file.open(newline='') as f:
        row,=csv.DictReader(f)
        return row

class Session:
    def __init__(self,body):
        self.c=config(body)
        self.mode=self.c['mode'];self.case=self.c['case']
        self.auto=body.get('auto') is True
        self.worker_ids=self.c.get('ids',[1,2,3,4])
        self.key=secrets.token_bytes(16) if self.mode=='host' else (bytes.fromhex(body['key']) if self.mode=='node' else b'')
        self.auth=Channel(self.key,self.mode=='host')
        self.cancel=threading.Event();self.go=threading.Event();self.kill1=threading.Event()
        self.proc={};self.socks=[];self.peers={};self.relays={};self.targets={};self.remote={};self.armed=set()
        self.created=CLOCK();self.start=None;self.end=self.created+90
        self.live='Starting';self.note='Preparing sockets';self.log=collections.deque(maxlen=40)
        self.events=0;self.serial=0;self.pending=[];self.rx=0
        self.parents={};self.counts=[0]*4;self.order=[];self.first=[];self.prev=None;self.down=0
        self.accepted=set();self.transfer=set();self.dups=0;self.out={};self.peak=0
        self.retries=0;self.lost=0;self.failed=False;self.killed=False;self.manual=False
        self.fragments={};self.answers={};self.issued=set();self.connected=set()
        self.drop=random.Random(self.c['seed']);self.held=None;self.missing_ack=False;self.reverse=False
        self.lags=[];self.totals={};self.memo={};self.escape=None;self.tag=secrets.token_hex(5)
        self.server_addr=None;self.written=False;self.returncodes={};self.tx_file=None
        self.lastpublish=0;self.since=0;self.drops_outside=0
        self.public={};self.folder=None;self.release=None
        self.publish(True)
    def event(self,kind,detail,w=0,t=0,a=0):
        self.events+=1
        line=[round((CLOCK()-self.created)*1000,2),kind,w,t,a,detail]
        self.log.appendleft(line)
        if self.tx_file:self.trace.writerow(line)
    def publish(self,force=False):
        now=CLOCK()
        if not force and now-self.lastpublish<.065:return
        self.lastpublish=now
        if self.start and self.live=='Running':self.since=round(now-self.start,3)
        jobs=[[] for _ in range(4)]
        for k,w in self.out.items():jobs[w-1].append(k)
        self.public=dict(tag=self.tag,state=self.live,detail=self.note,case=self.case,mode=self.mode,seed=self.c['seed'],
            compute=self.c['compute'],progress=len(self.accepted),counts=self.counts[:],dup=self.dups,
            moves=sorted(self.transfer),pending=len(self.out),peak=self.peak,jobs=jobs,seconds=self.since,
            traffic=self.rx,retries=self.retries,loss=self.lost,down=self.down,first=self.order[:8],
            mismatch=self.first,killed=self.killed,manual=self.manual,ready=sorted(self.remote),
            connected=sorted(self.connected),events=list(self.log),folder=str(self.folder or ''),metrics=dict(self.totals),
            ignored=self.drops_outside,hasServer=0 in self.proc,workerIds=self.worker_ids,server=self.server_addr,
            remaining=max(0,int(self.end-now)),armed=sorted(self.armed),port=self.c['port'],ip=self.c.get('ip',LO),
            pids={str(k):p.pid for k,p in self.proc.items()},exit=dict(self.returncodes),run=self.written)
    def state(self):
        s=dict(self.public)
        if self.mode=='host' and s['state'] in ('Starting','Waiting'):s['key']=self.key.hex()
        return s
    def endpoint(self,host=LO,port=0):
        s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM)
        self.socks.append(s);s.bind((host,port))
        check(s.getsockname()[0]==host,'Unexpected bind')
        return s
    def launch(self,i,endpoint,peers):
        check(i not in self.proc and len(self.proc)<5,'Unexpected launch')
        name='worker_'+str(i) if i else 'server'
        role='worker' if i else 'server'
        ports=','.join(str(p.getsockname()[1]) for p in peers)
        args=([i,'--server-ip',LO,'--port',ports,'--compute-ms',self.c['compute']] if i else
              ['--ip',LO,'--port',endpoint.getsockname()[1],'--tasks',1000,'--min-workers',4,'--max-runtime',125])
        cmd=[sys.executable,'-I','-B','-S','-u',str(ROOT/'child.py'),role,str(endpoint.fileno()),ports,*map(str,args),'--seed',str(self.c['seed'])]
        with (self.folder/(name+'.log')).open('xb') as out:
            self.proc[i]=subprocess.Popen(cmd,cwd=self.folder,pass_fds=(endpoint.fileno(),),stdin=subprocess.DEVNULL,
                stdout=out,stderr=subprocess.STDOUT,env={'LC_ALL':'C','HOME':str(self.folder),'TMPDIR':str(self.folder)})
        endpoint.close()
        self.event('Process',name+' started · PID '+str(self.proc[i].pid),i)
    def setup(self):
        RUNS.mkdir(mode=0o700,exist_ok=True)
        check(RUNS.resolve()==RUNS and RUNS.stat().st_uid==os.getuid() and not RUNS.stat().st_mode&0o022,'Unsafe runs directory')
        self.folder=Path(tempfile.mkdtemp(dir=RUNS,prefix=time.strftime('%Y%m%d-%H%M%S-')+self.mode+'-'))
        self.tx_file=(self.folder/'relay.csv').open('x',newline='',encoding='utf-8')
        self.trace=csv.writer(self.tx_file);self.trace.writerow(['elapsed_ms','event','worker','task','attempt','detail'])
        for i in self.worker_ids:self.relays[i]=self.endpoint()
        self.by_socket={v:k for k,v in self.relays.items()}
        self.lan=None
        if self.mode!='local':
            self.lan=self.endpoint(self.c['ip'],self.c['port'] if self.mode=='host' else 0)
        if self.mode=='node':
            self.hub=(self.c['host'],self.c['port'])
            self.note='Joining the hub. Check the address, code and worker numbers if this persists.'
        else:
            ep=self.endpoint();self.server_addr=ep.getsockname()
            self.launch(0,ep,list(self.relays.values()))
            self.note='Server started. Start four workers.' if self.mode=='local' else 'Join all four workers using the pairing code.'
        self.live='Waiting';self.end=CLOCK()+75
        if self.mode=='local' and self.auto:self.go.set()
        self.publish(True)
    def start_workers(self):
        self.live='Running';self.start=CLOCK();self.end=self.start+50
        self.note='Exchanging UDP datagrams'
        if self.mode!='host':
            for i in self.worker_ids:
                ep=self.endpoint();self.targets[i]=ep.getsockname();self.launch(i,ep,[self.relays[i]])
        self.event('Start',self.case+' · seed '+str(self.c['seed']))
        self.publish(True)
    def lan_send(self,i,op,data=b''):
        addr=self.remote[i] if self.mode=='host' else self.hub
        self.lan.sendto(self.auth.seal(i,op,data),addr)
    def lan_receive(self,raw,addr):
        if self.mode=='node' and addr!=self.hub:return
        decoded=self.auth.open(raw,addr)
        if not decoded:
            self.drops_outside+=1;return
        i,op,data=decoded
        if i not in self.worker_ids:return
        if self.mode=='host':
            if op==b'H' and not self.start:
                if i in self.remote and self.remote[i]!=addr:return
                if i not in self.remote:self.event('Paired','Worker '+str(i)+' ready',i)
                self.remote[i]=addr
                self.lan_send(i,b'P')
                return
            if self.remote.get(i)!=addr:return
            if op==b'K' and self.case=='crash' and i==1:
                if not self.killed:self.event('Crash','Worker 1 stopped on paired node',1)
                self.killed=True;return
            if op==b'D' and self.start:
                self.route(i,False,data)
        else:
            if op==b'P':self.armed.add(i)
            if op==b'G' and not self.start:
                remote_case,seed,compute=struct.unpack('!BHB',data)
                check(remote_case<len(CASES),'Bad scenario')
                self.case=CASES[remote_case];self.c.update(case=self.case,seed=number(seed,1,9999),compute=number(compute,1,40))
                self.start_workers()
            if op==b'D' and self.start:self.route(i,True,data)
    def send(self,i,down,raw):
        if self.mode=='host' and down or self.mode=='node' and not down:
            self.lan_send(i,b'D',raw)
        else:
            dst=self.targets[i] if down else self.server_addr
            check(dst[0]==LO,'Non-loopback project endpoint')
            self.relays[i].sendto(raw,dst)
    def crash(self):
        if self.killed:return
        check(1 in self.proc and self.proc[1].poll() is None,'Worker 1 is unavailable')
        self.proc[1].kill();self.killed=True
        self.event('Crash','Hard kill · Worker 1',1);self.note='Worker 1 stopped. Waiting for reassignment.'
        if self.mode=='node':
            for _ in range(3):self.lan_send(1,b'K')
    def observe(self,i,kind,t,a,body):
        if kind==0:
            self.connected.add(i);self.event('Join','Registration',i)
        if kind==3:
            check(1<=t<=1000 and a and len(body)>=2 and 0<=body[0]<body[1]<=2,'Invalid dispatch')
            ix,count=body[:2]
            parts=self.fragments.setdefault(t,{})
            check(parts.setdefault(ix,body[2:])==body[2:],'Fragment changed')
            if len(parts)==count:
                self.answers[t]=sum(map(int,b''.join(parts[j] for j in range(count)).split(b',')))
            key=(i,t,a)
            if key not in self.issued:
                self.issued.add(key)
                old=self.parents.get(t)
                if old and old!=i:
                    self.transfer.add(t);self.note=f'Task {t} moved from Worker {old} to Worker {i}.'
                    self.event('Transfer',self.note,i,t,a)
                elif old:self.retries+=1
            self.parents[t]=i
            if t not in self.accepted:self.out[t]=i
            self.peak=max(self.peak,len(self.out))
            self.event('Dispatch','Fragment %d/%d'%(ix+1,count),i,t,a)
        if kind==4:
            # Only the hub sees the whole assignment history. Nodes count local replies.
            if self.mode!='node':
                check((i,t,a) in self.issued and t in self.answers and int(body)==self.answers[t],'Unverified answer or assignment')
            if t in self.accepted:
                self.dups+=1;self.event('Duplicate','Repeated result',i,t,a)
            else:
                expected=len(self.accepted)+1
                if not self.first and expected!=t:self.first=[expected,t]
                if self.prev and t<self.prev:self.down+=1
                self.prev=t;self.order.append(t);self.accepted.add(t);self.counts[i-1]+=1
                self.out.pop(t,None)
                self.event('Result','Local answer' if self.mode=='node' else 'Sum checked',i,t,a)
        if kind==5:self.event('ACK','Result ACK',i,t,a)
        if kind==6:self.event('Shutdown','Server shutdown',i)
    def route(self,i,down,raw):
        kind,t,w,a,body=wire(raw)
        check(i==w and (kind in (1,3,5,6))==down,'Wrong worker or direction')
        if self.killed and i==1:return
        impair=self.mode!='node'
        if impair and self.case=='loss' and self.drop.random()<.10:
            self.lost+=1;self.event('Drop',TYPES[kind]+' · relay loss',i,t,a);return
        self.observe(i,kind,t,a,body)
        if i==1 and down and kind==3 and self.mode!='host' and not self.killed:
            automatic=self.case=='crash' and (self.counts[0]>=64 if self.mode=='node' else len(self.accepted)>=250)
            if automatic or self.kill1.is_set():
                self.manual=not automatic;self.crash();return
        if impair and down and self.case=='reorder':
            if kind==5 and t==1 and not self.missing_ack:
                self.missing_ack=True;self.lost+=1;self.event('Drop','First ACK withheld',i,t,a);return
            if kind==3 and t==10 and a==1:
                if body[0]==0:self.held=raw;return
                check(self.held,'Missing first fragment')
                self.send(i,True,raw);self.send(i,True,raw);self.reverse=True
                self.event('Reorder','Tail twice before first fragment',i,t,a)
                self.enqueue(i,self.held,.025);return
        if impair and down and self.case=='delay':self.enqueue(i,raw,.150)
        else:self.send(i,down,raw)
    def enqueue(self,i,raw,seconds):
        check(len(self.pending)<2048,'Relay queue limit')
        self.serial+=1;now=CLOCK()
        heapq.heappush(self.pending,(now+seconds,self.serial,i,raw,now))
    def loop(self):
        period=0
        while True:
            now=CLOCK()
            if self.cancel.is_set():raise Cancel()
            check(now<self.end,'Run deadline exceeded' if self.start else 'Startup expired. Start a new session.')
            check(self.rx<30000 and self.events<30000,'Traffic budget reached')
            for k,proc in self.proc.items():
                code=proc.poll()
                if code is not None:
                    self.returncodes[k]=code
                    check(code==0 or (k==1 and self.killed and code==-9),f'Process {k} exited {code}. Inspect its log.')
            if self.live=='Waiting':
                check(0 not in self.returncodes,'Server exited before startup')
                if self.mode!='node' and self.go.is_set() and (self.mode=='local' or len(self.remote)==4):
                    self.start_workers();period=0
            if self.start and len(self.returncodes)==len(self.proc) and not self.pending:break
            if now>=period:
                if self.mode=='node' and not self.start:
                    for i in self.worker_ids:self.lan_send(i,b'H')
                if self.mode=='host' and self.start:
                    for i in self.remote:
                        if i not in self.connected:self.lan_send(i,b'G',struct.pack('!BHB',CASES.index(self.case),self.c['seed'],self.c['compute']))
                period=now+.25
            while self.pending and self.pending[0][0]<=CLOCK():
                _,_,i,raw,queued=heapq.heappop(self.pending)
                self.send(i,True,raw)
                if raw[1]==5:self.lags.append((CLOCK()-queued)*1000)
            self.publish()
            wait=min(.012,max(0,self.pending[0][0]-CLOCK())) if self.pending else .012
            ready=select.select(list(self.by_socket)+([self.lan] if self.lan else []),[],[],wait)[0]
            for sock in ready:
                raw,addr=sock.recvfrom(2048);self.rx+=1
                if sock==self.lan:self.lan_receive(raw,addr);continue
                i=self.by_socket[sock]
                check(addr==self.server_addr or addr==self.targets.get(i),'Unexpected local UDP source')
                self.route(i,addr==self.server_addr,raw)

    def verify(self):
        if self.mode!='host':
            metrics_list=[metrics(self.folder/f'worker_{i}_metrics.csv') for i in self.worker_ids if not (self.killed and i==1)]
            self.totals.update(retries=sum(int(x['result_retransmissions']) for x in metrics_list),
                computed=sum(int(x['tasks_computed']) for x in metrics_list),reporting=len(metrics_list))
            check(all(x['exit_reason']=='shutdown' for x in metrics_list),'A worker exited without shutdown')
        if self.mode=='node':
            self.note='Worker processes finished. Check the host for the full queue verdict.'
            return
        sm=metrics(self.folder/'server_metrics.csv')
        self.totals.update(sm)
        with (self.folder/'server_packets.csv').open(newline='') as f:
            rows=list(csv.DictReader(f))
        first={};dup=0;owners={};changed=set();peak=0;pending=set()
        for row in rows:
            t=int(row['task_id']);i=int(row['worker_id'])
            if row['message_type']=='TASK_DISPATCH' and row['direction']=='SEND':
                if owners.get(t,i)!=i:changed.add(t)
                owners[t]=i;pending.add(t);peak=max(peak,len(pending))
            if row['message_type']=='TASK_RESULT' and row['direction']=='RECV':
                if t in first:dup+=1
                else:first[t]=i;pending.discard(t)
        with (self.folder/'order.csv').open('x',newline='') as f:
            w=csv.writer(f);w.writerow(['completion_rank','task_id','worker_id','expected_sum','in_id_order'])
            for idx,(t,worker) in enumerate(first.items(),1):w.writerow([idx,t,worker,self.answers.get(t),int(idx==t)])
        self.order=list(first)
        self.counts=[list(first.values()).count(i) for i in range(1,5)]
        self.down=sum(x>y for x,y in zip(self.order,self.order[1:]))
        self.first=next(([n,t] for n,t in enumerate(self.order,1) if t!=n),[])
        self.peak=peak;self.dups=dup;self.transfer=changed
        self.totals.update(ascending=not self.first,one_at_time=peak<=1,
            validated_ids=len(self.accepted),distinct_server_ids=len(first),actual_transfers=len(changed),
            fragmented=sum(len(v)>1 for v in self.fragments.values()),delayed_acks=len(self.lags),
            min_ack_hold_ms=round(min(self.lags),3) if self.lags else None)
        check(set(first)==self.accepted==set(range(1,1001)) and not pending,'Incomplete or unmatched result IDs')
        check(sm['tasks_completed']=='1000' and sm['wrong_results']=='0','Server recorded missing or wrong answers')
        check(int(sm['duplicate_results_dropped'])==dup,'Duplicate counter mismatch')
        check(self.totals['fragmented']==100,'Unexpected fragment count')
        if self.case=='baseline' and not self.manual:
            check(dup==0 and all(self.counts),'Duplicate receipts or inactive worker')
            if self.mode=='local':check(self.totals['computed']==1000,'Repeated computation')
        if self.case=='crash' or self.manual:
            check(self.killed and changed and sm['workers_timed_out']=='1','No confirmed crash recovery')
            check(len(changed)==int(sm['reassigned_task_count']),'Requeue and transfer counts differ')
        if self.case=='loss':check(self.lost>0 and dup>0,'No loss or duplicate suppression demonstrated')
        if self.case=='delay':check(len(self.lags)>=1000 and min(self.lags)>=149,'Insufficient ACK hold evidence')
        if self.case=='reorder':check(self.missing_ack and self.reverse and dup,'Reordering recovery not demonstrated')
        self.note='1,000 sums verified. Server records reconciled.'
        if self.case=='external':self.note+=' Verify any outside impairment separately.'
    def run(self):
        result='Finished'
        try:
            self.setup();self.loop()
            self.since=round(CLOCK()-self.start,3)
            self.verify()
        except Cancel:
            result='Stopped';self.note='Stopped by operator. Partial records preserved.'
        except Exception as e:
            result='Error';self.note=f'{type(e).__name__}: {e}'[:240]
        finally:
            for p in self.proc.values():
                if p.poll() is None:
                    try:p.kill()
                    except ProcessLookupError:pass
            for k,p in self.proc.items():
                try:self.returncodes[k]=p.wait(timeout=1)
                except subprocess.TimeoutExpired:result='Error';self.note='Child process cleanup failed'
            for s in self.socks:s.close()
            try:
                self.live=result
                if self.tx_file:
                    self.event(result,self.note);self.tx_file.close()
                self.publish(True)
                if self.folder:
                    with (self.folder/'summary.json').open('x',encoding='utf-8') as out:
                        json.dump(dict(revision=PIN,config=self.c,final=self.public),out,indent=2)
                    self.written=True
            except Exception as e:self.live='Error';self.note=f'Could not save summary: {e}'
            self.publish(True)
