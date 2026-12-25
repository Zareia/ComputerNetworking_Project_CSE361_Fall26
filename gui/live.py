"""Local-only GUI service. Start with python3 -I -B -S live.py"""
import argparse, hashlib, importlib.util, io, json, os, secrets, signal, socket
import sys, threading, time, webbrowser, zipfile
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from socketserver import ThreadingMixIn

ROOT=Path(__file__).resolve().parent
if sys.platform not in ('darwin','linux'):
    raise SystemExit('Use macOS or Linux (Windows users can use WSL2 for local experiments).')
if __name__=='__main__' and not (sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode):
    os.execv(sys.executable,[sys.executable,'-I','-B','-S',str(Path(__file__).resolve()),*sys.argv[1:]])
spec=importlib.util.spec_from_file_location('engine',ROOT/'engine.py')
engine=importlib.util.module_from_spec(spec)
spec.loader.exec_module(engine)

class Manager:
    def __init__(self,local_only=False):
        self.local_only=local_only
        self.token=secrets.token_urlsafe(32);self.session=None;self.job=None
        self.lock=threading.Lock();self.history=[]
        self.last=time.monotonic();self.shutdown=threading.Event()
    def active(self):return self.job is not None and self.job.is_alive()
    def close(self):
        with self.lock:
            self.shutdown.set()
            if self.active():self.session.cancel.set()
        if self.job:self.job.join(7)
    def command(self,body):
        with self.lock:
            cmd=body['cmd']
            self.last=time.monotonic()
            if self.shutdown.is_set():raise ValueError('Dashboard closing')
            if cmd=='start':
                if self.active():raise ValueError('Finish or stop the current session first.')
                if len(self.history)>=30:raise ValueError('Session limit reached. Quit and relaunch.')
                s=engine.Session(body)
                if self.local_only and any(s.c.get(k,engine.LO)!=engine.LO for k in ('ip','host')):
                    raise ValueError('This dashboard is restricted to loopback addresses.')
                self.session=s;self.history.append(s)
                self.job=threading.Thread(target=s.run,name='RJDAP controller')
                self.job.start()
            elif cmd=='quit':
                if self.active():self.session.cancel.set()
                self.shutdown.set()
            elif cmd in ('go','stop','kill'):
                s=self.session
                if not s or not self.active() or s.tag!=body.get('tag'):raise ValueError('No matching live session')
                if cmd=='stop':s.cancel.set()
                elif cmd=='kill':
                    if s.mode!='local' or s.live!='Running' or s.case!='baseline' or s.killed:
                        raise ValueError('Manual crash is available during a local baseline.')
                    s.kill1.set()
                else:
                    if s.mode=='node' or s.live!='Waiting' or (s.mode=='host' and len(s.remote)!=4):
                        raise ValueError('Wait for the server and all four worker slots.')
                    s.go.set()
            elif cmd!='state':raise ValueError('Unknown action')
            return dict(localOnly=self.local_only,busy=self.active(),now=self.session.state() if self.session else None,
                past=[{k:s.public[k] for k in ('tag','state','case','mode','seed','seconds','progress','dup','moves','metrics','manual')} for s in self.history[::-1] if s.written])
    def archive(self,tag):
        with self.lock:
            s=next((x for x in self.history if x.tag==tag and x.written),None)
            if not s:raise ValueError('Summary not available.')
            out=io.BytesIO()
            with zipfile.ZipFile(out,'w',zipfile.ZIP_DEFLATED) as z:
                for p in sorted(s.folder.iterdir()):
                    if p.is_symlink() or not p.is_file() or p.suffix not in ('.csv','.json','.log'):continue
                    if p.stat().st_size>5*1024*1024:raise ValueError('Oversize log')
                    z.write(p,s.folder.name+'/'+p.name)
            return out.getvalue()

class WebServer(ThreadingMixIn,HTTPServer):
    daemon_threads=False
    allow_reuse_address=False
    def server_bind(self):
        # Avoid hostname lookup in HTTPServer.server_bind.
        self.socket.bind(self.server_address)
        self.server_address=self.socket.getsockname()
        self.server_name,self.server_port=self.server_address
        self.origin=f'http://127.0.0.1:{self.server_port}'
    def get_request(self):
        s,addr=super().get_request()
        s.settimeout(3);return s,addr

class Handler(BaseHTTPRequestHandler):
    def log_message(self,*a):pass
    def send_data(self,status,mime,data):
        self.send_response(status)
        for k,v in [('X-Content-Type-Options','nosniff'),('Referrer-Policy','no-referrer'),
                    ('X-Frame-Options','DENY'),('Cache-Control','no-store'),('Cross-Origin-Resource-Policy','same-origin'),
                    ('Content-Type',mime),('Content-Length',str(len(data))),('Connection','close')]:
            self.send_header(k,v)
        policy="default-src 'none'; connect-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src data: blob:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'"
        self.send_header('Content-Security-Policy',policy)
        self.end_headers()
        try:self.wfile.write(data)
        except (ConnectionError,TimeoutError):pass
    def fail(self,status):self.send_data(status,'text/plain',b'Request rejected')
    def host_ok(self):
        return self.client_address[0]==engine.LO and self.headers.get_all('Host')==[self.server.origin[7:]]
    def do_GET(self):
        if not self.host_ok():return self.fail(403)
        files={'/':('dashboard.html','text/html; charset=utf-8'),'/reports':('../results/plots/RJDAP.html','text/html; charset=utf-8'),
            '/figures.pdf':('../results/plots/graphs/Team19-graphs.pdf','application/pdf')}
        if self.path not in files:return self.fail(404)
        name,mime=files[self.path]
        self.send_data(200,mime,(ROOT/name).read_bytes())
    def do_POST(self):
        m=self.server.manager
        if (not self.host_ok() or self.path!='/api' or self.headers.get('Origin')!=self.server.origin or
            self.headers.get('Content-Type')!='application/json' or self.headers.get('Transfer-Encoding') or
            not secrets.compare_digest(self.headers.get('X-Lab','').encode(),m.token.encode())):return self.fail(403)
        try:
            n=int(self.headers['Content-Length'])
            if not 0<n<=1500:return self.fail(413)
            body=json.loads(self.rfile.read(n))
            if body['cmd']=='archive':return self.send_data(200,'application/zip',m.archive(body['tag']))
            self.send_data(200,'application/json',json.dumps(m.command(body)).encode())
        except (KeyError,ValueError,TypeError,OverflowError) as e:
            self.send_data(400,'application/json',json.dumps(dict(error=str(e)[:150])).encode())
def main():
    args=argparse.ArgumentParser(description=__doc__)
    args.add_argument('--no-browser',action='store_true')
    args.add_argument('--loopback-only',action='store_true',help='Disallow physical network endpoints')
    a=args.parse_args()
    if os.geteuid()==0:raise SystemExit('Use an ordinary user account.')
    os.umask(0o077)
    m=Manager(a.loopback_only)
    with WebServer((engine.LO,0),Handler) as srv:
        srv.manager=m;srv.timeout=.2
        url=srv.origin+'/#'+m.token
        print('Open this private local address in your browser:',url,flush=True)
        print('Quit in the dashboard or press Ctrl-C in this terminal.',flush=True)
        for sig in (signal.SIGTERM,signal.SIGHUP):
            signal.signal(sig,lambda *_:m.shutdown.set())
        if not a.no_browser:
            try:webbrowser.open(url,new=2)
            except webbrowser.Error:pass
        try:
            while not m.shutdown.is_set() and time.monotonic()-m.last<600:
                srv.handle_request()
        except KeyboardInterrupt:pass
        finally:m.close()
if __name__=='__main__':main()
