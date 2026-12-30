"""External one-shot acceptance: stock product process, real XTest and a synthetic loopback peer.

Production mode accepts only the installed ELF. A separately named local source
analog validates this driver's inputs, not the build, artifact, or packaged UI.
No Tk send/eval, product imports, GUI monkeypatching, source writes or models.
"""
from contextlib import closing, contextmanager
from http.client import HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import signal
import socket
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
import frozen_unix_acceptance as qa
from private_x11_controls import X11

PORT=8765
EXE=Path("/opt/dottttt/Dottttt")
WINDOW="Dottttt · 个人助手"
PREF, REVIEW="本机模型目标","本条消息 · 本机模型"
MODEL, QUESTION, ANSWER="fixture-once", "Fold one paper crane", "Synthetic amber crane reply"
OTHER="Other synthetic thread witness"
SYSTEM=("以用户当前的语言简洁回答这条消息。你只能生成文本，不能执行操作、访问附件、"
        "查看历史或读取记忆；不要声称已执行这些操作。")
need=qa.require


def single(items,label):
    items=list(items)
    need(len(items)==1,f"expected one visible {label}, found {len(items)}")
    return items[0]


def pause_until(fn,label,seconds=5):
    return qa.await_condition(fn,label,seconds)


def center(x,w):
    x.click(w.x+w.width//2,w.y+w.height//2)


def family(x,win):
    allw=x.children(win)
    kids={}
    for n in allw:
        kids.setdefault(n.parent,[]).append(n)
    return allw,kids


class HeaderNotMapped(RuntimeError):
    """The metadata traversal returned a chat header with no mapped children."""


def layout(x):
    win=x.window(WINDOW)
    need(win,"ordinary window absent")
    nodes,k=family(x,win)
    # Main split: sidebar and conversation are siblings of equal height.
    splits=[sorted(k[n.id],key=lambda w:w.x) for n in nodes if len(k.get(n.id,()))==2 and
            n.width>win.width*.85 and n.height>win.height*.55 and
            all(w.height>=n.height-2 and w.width<n.width for w in k[n.id])]
    side,conv=single(splits,"chat split")
    direct=k[conv.id]
    # History and composer stack in the right pane, between its header and send row.
    head=min(direct,key=lambda w:w.y)
    if head.id not in k:
        raise HeaderNotMapped("no mapped children in chat header snapshot")
    heading=sorted(k[head.id],key=lambda w:w.x)
    need(len(heading)>=2 and heading[-1].width<head.width*.5,"model action not visible in chat header")
    composer=single((w for w in direct if w.id not in k and w.width>conv.width*.75 and
                     w.height>35),"text composer")
    scroll=single((w for w in direct if w.width>conv.width*.75 and w.height>composer.height and
                   len(k.get(w.id,()))==2),"message view")
    history=max(k[scroll.id],key=lambda w:w.width)
    listbox=single((w for w in k[side.id] if w.height>side.height*.5),"thread list")
    return heading[-1],composer,history,listbox


def dialog(x,title):
    return pause_until(lambda: w if (w:=x.window(title)) and w.width>100 and w.height>100 and len(x.children(w))>5 else None,"fully mapped "+title)


def entry_pair(x,w):
    def fields():
        nodes,k=family(x,w)
        out=[]
        for parent in nodes:
            c=k.get(parent.id,())
            if len(c)!=4: continue
            # Model and port are separate wide entries in a right-hand column.
            lines=sorted((v for v in c if v.width>parent.width*.5),key=lambda v:v.y)
            if len(lines)==2 and abs(lines[0].x-lines[1].x)<=2 and lines[1].y>lines[0].y:
                out.append(lines)
        need(len(out)<=1,"ambiguous target form")
        return out[0] if out else None
    return pause_until(fields,"target form fields")


def pairs(x,w):
    nodes,k=family(x,w)
    out=[]
    for n in nodes:
        c=sorted(k.get(n.id,()),key=lambda v:v.x)
        if (len(c)==2 and abs(c[0].y-c[1].y)<=2 and c[0].x+c[0].width<=c[1].x
                and 15<min(c[0].height,c[1].height)<=max(c[0].height,c[1].height)<55
                and min(c[0].width,c[1].width)>30):
            out.append((n,c))
    return sorted(out,key=lambda p:p[0].y)


def copy_text(x,field,line=False):
    center(x,field)
    if line:
        x.key('Home');x.key('Shift_L','End')
    else:
        x.key('Control_L','slash')  # Tk's actual X11 Select All virtual event.
    x.reset_clipboard()
    x.key('Control_L','c')
    value=x.clipboard()
    return value if line else value.removesuffix('\n')  # Only Tk Text's terminating newline.


def wait_copy(x,field,wanted,label,*,line=False,reject=None):
    def read():
        try:
            observed=field() if callable(field) else field
        except HeaderNotMapped:
            # No clipboard or input operation has started. Only this specific
            # incomplete metadata snapshot gets another poll in the same 6 s.
            return False
        try:
            value=copy_text(x,observed,line)
        except RuntimeError as exc:
            # An empty/repainting text control occasionally has no selection.
            # Retry observation only. All other Xlib, focus and I/O errors fail.
            if str(exc) == "no clipboard owner for selected fixture text":
                return False
            raise
        if reject is not None:
            need(reject not in value,"other-thread answer appeared in current conversation")
        return wanted(value)
    return pause_until(read,label,6)


def review(x,typed=True):
    x.focus(x.window(WINDOW))
    action,compose,_,_=layout(x)
    if typed:
        center(x,compose);x.type(QUESTION)
        wait_copy(x,compose,lambda value:value==QUESTION,"composer displays exact authored question")
    center(x,action)
    w=dialog(x,REVIEW)
    x.focus(w)
    rows=entry_pair(x,w)
    wait_copy(x,rows[0],lambda value:value==MODEL,"remembered model shown in target field",line=True)
    return w,rows


def preview(x,w,port):
    rows=entry_pair(x,w)
    wait_copy(x,rows[1],lambda value:value==str(port),"remembered port shown",line=True)
    controls=pairs(x,w)
    need(len(controls)==2,"target save and review action bars ambiguous")
    center(x,controls[-1][1][-1])  # Rightmost in lower bar: review, not transmit.
    def in_review():
        nodes,k=family(x,w)
        result=[max(c,key=lambda a:a.width) for c in k.values()
                if len(c)==2 and max(a.width for a in c)>w.width*.65 and
                min(a.width for a in c)<30 and min(a.height for a in c)>45]
        return single(result,"read-only full-body preview") if result else None
    widget=pause_until(in_review,"visible one-shot consent")
    wait_copy(x,widget,lambda value:value==QUESTION,"final review displays exact literal question")
    def final():
        current=x.window(REVIEW)
        if not current:return None
        pair=pairs(x,current)
        return single(pair,"final confirmation button pair")[1] if pair else None
    try: return pause_until(final,"visible final button pair")
    except RuntimeError:
        nodes,k=family(x,x.window(REVIEW) or w)
        raise RuntimeError("missing consent bar: "+str([[(v.width,v.height,v.x,v.y) for v in c] for c in k.values()]))



@contextmanager
def fake_peer():
    class Peer(ThreadingHTTPServer):
        def get_request(self):
            peer,addr=super().get_request()
            self.accepted.append(addr)
            return peer,addr
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args): pass
        def do_POST(self):
            n=int(self.headers.get('Content-Length','0'))
            if not 1<=n<=32768: self.send_error(400);return
            server=self.server
            server.wire.append((self.command,self.path,self.rfile.read(n)))
            server.seen.set()
            if not server.release.wait(14): return
            raw=json.dumps({"model":MODEL,"choices":[{"index":0,"finish_reason":"stop",
                "message":{"role":"assistant","content":ANSWER}}]}).encode()
            self.send_response(200);self.send_header('Content-Type','application/json')
            self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)
    with Peer(('127.0.0.1',0),Handler) as p:
        p.accepted=[];p.wire=[];p.seen=Event();p.release=Event()
        thread=Thread(target=p.serve_forever,kwargs={'poll_interval':.025},daemon=True);thread.start()
        try: yield p
        finally: p.release.set();p.shutdown();thread.join(2)


@contextmanager
def boot(argv,env,x,root,analog):
    need(qa.no_listener(PORT),"ordinary endpoint already occupied")
    need(not x.window(WINDOW),"ordinary window present before launch")
    p=subprocess.Popen(argv,env=env,cwd=root,stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    try:
        def ready():
            need(p.poll() is None,"ordinary executable exited early")
            if not x.window(WINDOW): return False
            if not qa.x11_visible(env,p.pid) or qa.listeners(p.pid,env,allow_empty=True)!=['127.0.0.1:8765']:
                return False
            try: return qa.request(PORT,qa.BASE)
            except (OSError,HTTPException): return False
        info=pause_until(ready,"ordinary window and own loopback service",36)
        proc=Path('/proc')/str(p.pid)
        need((proc/'exe').samefile(argv[0]) and (proc/'cmdline').read_bytes()==b''.join(
             os.fsencode(arg)+b'\0' for arg in argv),"executable/arguments changed")
        if not analog: need(len(argv)==1 and Path(argv[0])==EXE,"package must use ordinary no-argument entry")
        need(info['model_enabled'] is False and qa.request(PORT,'/api/config')['mode']=='offline',"default not offline")
        x.focus(x.window(WINDOW))
        yield p.pid
    finally:
        if p.poll() is None: p.send_signal(signal.SIGTERM)
        rc=qa.finish(p)
        need(rc in (0,143),"native process did not retire normally")
    need(qa.no_listener(PORT) and not x.window(WINDOW),"prior view or service survived exit")


def texts(t):
    return [(r['role'],r['text']) for r in qa.request(PORT,qa.BASE+'/threads/'+t)['messages']]


def prove_peer_process(pid,peer):
    # The synthetic provider deliberately holds its response here. Match the
    # observed four-tuple and socket inode to an actual FD in the app process.
    addr,client_port=single(peer.accepted,"confirmed provider connection")
    need(addr=="127.0.0.1","provider client was not loopback")
    client=f"0100007F:{client_port:04X}"
    target=f"0100007F:{peer.server_port:04X}"
    listing=Path("/proc/self/net/tcp").read_text().splitlines()[1:]
    inode=single((v[9] for line in listing if (v:=line.split())[1:4]==[client,target,"01"]),
                 "established application/provider socket")
    links=set()
    for fd in (Path("/proc")/str(pid)/"fd").iterdir():
        try: links.add(os.readlink(fd))
        except FileNotFoundError: pass  # Unrelated short-lived app HTTP FDs.
    need(f"socket:[{inode}]" in links,"confirmed HTTP request socket is not owned by the launched application")


def counts(db):
    with closing(sqlite3.connect(db.as_uri()+'?mode=ro',uri=True)) as c:
        return c.execute('SELECT thread_id,state,attempts FROM assistant_turn_operations '
                         'WHERE id IN (SELECT operation_id FROM assistant_native_turn_origins)').fetchall()


def run(binary,analog=False):
    qa.loopback_only_linux()
    need(sys.platform=='linux' and (analog or os.geteuid()!=0),"private Linux QA owner only")
    if not analog:
        need(binary==EXE and binary.resolve(strict=True)==binary,"unexpected packaged executable")
        with binary.open('rb') as f: need(f.read(4)==b'\x7fELF',"not the packaged ELF")
    argv=([sys.executable,'-B',str(binary.resolve(strict=True))] if analog else [str(binary)])
    with TemporaryDirectory(prefix="dot-one-shot-ui-",dir=Path.home()) as raw:
        root=Path(raw); env=qa.display(qa.isolated_environment(root))
        db=Path(env['HOME'])/'.local/share/dottttt/assistant.sqlite'
        db.parent.mkdir(mode=0o700,parents=True)
        db.touch(mode=0o600)
        # A valid blank personal DB avoids first-launch consent for creating a
        # workspace; that separate UI has its own acceptance. No product imports.
        with closing(sqlite3.connect(db)) as c: c.execute('PRAGMA user_version=0')
        with X11(env) as x, fake_peer() as peer:
            print("one-shot controls: first launch and explicit target configuration",file=sys.stderr,flush=True)
            with boot(argv,env,x,root,analog):
                b=qa.request(PORT,qa.BASE+'/threads',{'title':'Same synthetic title'})['id']
                a=qa.request(PORT,qa.BASE+'/threads',{'title':'Same synthetic title'})['id']
                qa.request(PORT,qa.BASE+'/threads/'+b,{'text':OTHER})
                baseline_b=texts(b)
                center(x,layout(x)[0])
                w=dialog(x,PREF);x.focus(w); model,port=entry_pair(x,w)
                center(x,model);x.type(MODEL);center(x,port);x.type(str(peer.server_port))
                bar=single(pairs(x,w),"explicit remember/clear pair")
                center(x,bar[1][0]); x.key('Escape')
                pause_until(lambda:not x.window(PREF),"close target configuration")
                leaf=single((db.parent/'native-text-endpoint').glob('selection-v1-*.json'),'saved target file')
                saved=json.loads(leaf.read_text()); need((saved.get('model'),saved.get('port'))==(MODEL,peer.server_port),'wrong saved target')
                need(not peer.accepted and not peer.wire and counts(db)==[],"configuration contacted provider")
            print("one-shot controls: restart and cancel literal preview",file=sys.stderr,flush=True)
            with boot(argv,env,x,root,analog) as app_pid:
                # A is the newest of two identically titled conversations; prove
                # all projection/receipt claims with persisted thread identity.
                time.sleep(.3)  # let initial asynchronous selection paint before UI validation
                w,_=review(x)
                cancel,_=preview(x,w,peer.server_port)
                center(x,cancel)
                pause_until(lambda:not x.window(REVIEW),"dismiss final review")
                need(not peer.accepted and not peer.wire and counts(db)==[] and texts(a)==[],
                     "cancel contacted peer or wrote a one-shot turn")
                print("one-shot controls: original-draft confirmation and delayed reply",file=sys.stderr,flush=True)
                w,_=review(x,typed=False)
                _,confirm=preview(x,w,peer.server_port)
                need(not peer.accepted and not peer.wire,"provider contacted before final confirmation")
                center(x,confirm)
                need(peer.seen.wait(3),"explicit confirmation produced no request")
                prove_peer_process(app_pid,peer)
                need(counts(db)==[(a,'running',1)],"one-shot not attached to original thread")
                x.focus(x.window(WINDOW))
                _,_,_,lst=layout(x)
                # Use the native listbox keyboard, not guessed font-height
                # coordinates: home selects A, one down selects adjacent B.
                x.click(lst.x+min(30,lst.width//2),lst.y+8)
                x.key('Home');x.key('Down')
                wait_copy(x,lambda:layout(x)[2],lambda value:OTHER in value,
                          "other conversation visible while A reply pending",reject=ANSWER)
                peer.release.set()
                pause_until(lambda:counts(db)==[(a,'complete',1)],"one durable answer on A")
                wait_copy(x,lambda:layout(x)[2],lambda value:OTHER in value,
                          "B remains visible after completion",reject=ANSWER)
                need(texts(a)==[('user',QUESTION),('assistant',ANSWER)] and texts(b)==baseline_b,
                     "model reply not confined to original thread")
            print("one-shot controls: final restart without replay",file=sys.stderr,flush=True)
            with boot(argv,env,x,root,analog):
                wait_copy(x,lambda:layout(x)[2],lambda value:QUESTION in value and ANSWER in value,
                          "original response visible after restart",reject=OTHER)
                need(counts(db)==[(a,'complete',1)] and texts(b)==baseline_b,"restart replay or redirected receipt")
            need(len(peer.accepted)==1 and len(peer.wire)==1,"unexpected provider connects/replays")
            method,path,body=peer.wire[0]
            msg=json.loads(body)
            need((method,path)==('POST','/v1/chat/completions') and msg=={'model':MODEL,'stream':False,
                'max_tokens':1536,'messages':[{'role':'system','content':SYSTEM},{'role':'user','content':QUESTION}]},
                "actual wire not exact approved single literal; history/other content not allowed")
    print("PASS: source analog one-shot controls" if analog else "PASS: installed frozen one-shot controls")


if __name__=='__main__':
    if len(sys.argv)==3 and sys.argv[1]=='--source-analog':
        f=Path(sys.argv[2]); need(f.name=='unix_frozen_linux_entry.py',"wrong source analog"); run(f,True)
    elif len(sys.argv)==2: run(Path(sys.argv[1]))
    else: raise SystemExit("usage: installed executable (or --source-analog exact-stock-linux-entry)")
