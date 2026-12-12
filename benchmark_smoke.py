from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler
from server import ThreadingHTTPServer
from pathlib import Path
import http.client,json,socket,subprocess,sys,tempfile,threading,time
root=Path(__file__).resolve().parent
sys.path.insert(0,str(root))
from assistant_store import AssistantStore
from desktop import LocalAPI
last=[]
class Model(BaseHTTPRequestHandler):
    def log_message(self,*a):pass
    def do_POST(self):
        assert self.path=='/v1/chat/completions'
        data=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        last.append(data['messages'])
        b=json.dumps({'choices':[{'message':{'content':'Verified synthetic answer'},'finish_reason':'stop'}]}).encode()
        self.send_response(200); self.send_header('Content-Length',str(len(b))); self.end_headers();self.wfile.write(b)
m=ThreadingHTTPServer(('127.0.0.1',0),Model)
threading.Thread(target=m.serve_forever,daemon=True).start()
with socket.socket() as s:
    s.bind(('127.0.0.1',0)); port=s.getsockname()[1]
api=LocalAPI(port)
def raw(path):
    n=http.client.HTTPConnection('127.0.0.1',port,timeout=3)
    try:
        n.request('GET',path);r=n.getresponse();return r.status,r.read(),dict(r.getheaders())
    finally:n.close()
R='/api/assistant'
try:
    with tempfile.TemporaryDirectory(prefix="assistant-ui-e2e-") as d:
        db=Path(d)/'state.sqlite'
        args=[sys.executable,'-B','server.py','--db',str(db),'--port',str(port),'--model','local-fixture',
              '--model-url',f'http://127.0.0.1:{m.server_port}/v1/chat/completions']
        def up():
            p=subprocess.Popen(args,cwd=root,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True)
            for _ in range(100):
                if p.poll() is not None:raise RuntimeError(p.stdout.read())
                try:
                    api.request(R);return p
                except Exception:time.sleep(.04)
            p.terminate();p.wait(timeout=4);raise RuntimeError('startup timeout')
        p=up()
        try:
            status,page,head=raw('/assistant')
            assert status==200 and b'/api/assistant' in page and 'Content-Security-Policy' in head
            a=api.request(R+'/threads',{'title':'synthetic Alpha'})
            b=api.request(R+'/threads',{'title':'synthetic Beta'})
            aid,bid=a['id'],b['id']
            mem=api.request(R+'/memory',{'text':'SYNTHETIC preference for concise tables'})
            api.request(R+'/threads/'+aid,{'text':'synthetic Alpha first fact'})
            api.request(R+'/threads/'+bid,{'text':'synthetic Beta separate'})
            api.request(R+'/threads/'+aid,{'text':'synthetic Alpha follow-up'})
            assert 'Alpha first fact' in str(last[-1]) and 'Beta separate' not in str(last[-1])
            assert 'concise tables' in str(last[-1])
            updated=api.request(R+'/memory',{'id':mem['id'],'text':'SYNTHETIC preference for short prose'})
            assert updated['id']==mem['id'] and updated['text'].endswith('short prose')
            api.request(R+'/threads/'+aid,{'text':'after memory edit'})
            assert 'short prose' in str(last[-1]) and 'concise tables' not in str(last[-1])
            api.request(R+'/memory',{'id':mem['id'],'delete':True})
            api.request(R+'/threads/'+aid,{'text':'after memory deletion'})
            assert 'concise tables' not in str(last[-1])
            plan=api.request(R+'/reminders',{'text':'synthetic alarm','due_at':(datetime.now(timezone.utc)+timedelta(seconds=3)).isoformat()})
            cancelled=api.request(R+'/reminders',{'text':'cancel before firing','due_at':plan['due_at']})
            api.request(R+'/reminders',{'id':cancelled['id'],'cancel':True})
            # Read from a separate store connection, without an HTTP GET that can tick.
            other=AssistantStore(db)
            try:
                for _ in range(100):
                    alerts=[x for x in other.alerts() if x.get('reminder_id')==plan['id']]
                    if alerts:break
                    time.sleep(.08)
                assert len(alerts)==1,other.alerts()
            finally:other.close()
            follow=api.request(R+'/followups',{'text':'Synthetic follow-up','next_step':'Check the fixture',
                       'due_at':(datetime.now(timezone.utc)+timedelta(hours=1)).isoformat()})
            assert follow['state']=='open' and follow['reminder_id']
            draft=api.request(R+'/drafts',{'text':'# Synthetic result\nSafe staged content'})
            url=R+'/artifacts/'+draft['id']
            assert raw(url)[0]==404
            api.request(R+'/drafts',{'id':draft['id'],'approve':True})
            res=raw(url)
            assert res[0]==200 and res[1]==b'# Synthetic result\nSafe staged content' and 'attachment' in res[2]['Content-Disposition']
            p.terminate();p.wait(timeout=5);p=up()
            assert len(api.request(R+'/threads/'+aid)['messages'])==8
            assert any(x['id']==follow['id'] and x['state']=='open' for x in api.request(R)['followups'])
            done=api.request(R+'/followups',{'id':follow['id'],'complete':True})
            assert done['state']=='done' and done['completed_at']
            assert next(x for x in api.request(R)['reminders'] if x['id']==follow['reminder_id'])['state']=='cancelled'
            persisted=api.request(R)
            assert next(x for x in persisted['reminders'] if x['id']==cancelled['id'])['state']=='cancelled'
            assert not any(x['reminder_id']==cancelled['id'] for x in persisted['alerts'])
            assert len([x for x in api.request(R)['alerts'] if x.get('reminder_id')==plan['id']])==1
            assert raw(url)[1]==res[1]
            print('E2E PASSED: shared HTTP conversations, context isolation, memory edit/deletion, persisted follow-up completion/cancellation, reminder cancellation, timer with no connected client, persisted approval-gated Markdown, restart/no duplicates.')
        finally:
            if p.poll() is None:p.terminate();p.wait(timeout=5)
finally:
    m.shutdown();m.server_close()
