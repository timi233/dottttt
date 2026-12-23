"""Installed, out-of-process ordinary Linux archive checks on a disposable display.

No product imports in the test, no Tk send, and no commands injected into the
application. Seed via its first-party service before the measured GUI phases.
"""
import argparse
from contextlib import closing, contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import signal
import socket
import sqlite3
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0,str(Path(__file__).resolve().parent))  # QA siblings only.
import frozen_unix_acceptance as qa
from private_x11_controls import X11

MAIN='Dottttt · 个人助手'
REVIEW='导出当前聊天记录'
SAVE='另存聊天存档（勿覆盖已有文件）'
OPEN='选择要只读查看的聊天存档'
VIEW='聊天存档 · 只读'
TITLE='Same fixture title'
A='Archive this synthetic first-party note A74.'
B='Different synthetic private note B29.'
PORT=8765


def wait(fn, what):
    return qa.await_condition(fn,what,6)


@contextmanager
def native(binary, root, env, x, stage, installed):
    qa.require(qa.no_listener(PORT), 'default port busy before '+stage)
    with (root/(stage+'.log')).open('wb') as log:
        p=subprocess.Popen([str(binary)],env=env,cwd=root,stdin=subprocess.DEVNULL,
                           stdout=log,stderr=subprocess.STDOUT)
        try:
            def ready():
                qa.require(p.poll() is None,'ordinary app closed unexpectedly: '+stage)
                win=x.window(MAIN)
                if not win or not qa.listeners(p.pid,env,allow_empty=True):
                    return False
                qa.require(qa.listeners(p.pid,env)==[f'127.0.0.1:{PORT}'],'unexpected product listener')
                if installed:
                    proc=Path('/proc')/str(p.pid)
                    qa.require((proc/'exe').samefile(binary) and proc.stat().st_uid==os.geteuid() and
                               (proc/'cmdline').read_bytes()==os.fsencode(binary)+b'\0',
                               'not the ordinary installed executable without arguments')
                qa.require(qa.request(PORT,qa.BASE)['model_enabled'] is False,'not default offline')
                return win
            yield qa.await_condition(ready,'visible ordinary desktop '+stage,42)
        finally:
            if p.poll() is None:
                p.terminate()
                code=qa.finish(p)
                qa.require(code in (0,128+signal.SIGTERM),'unclean ordinary app exit')
            wait(lambda:qa.no_listener(PORT),'ordinary listener released')


def dump(db):
    with closing(sqlite3.connect(db.as_uri()+'?mode=ro',uri=True)) as c:
        return tuple(c.iterdump())


def text_leaf(x,parent,area):
    tree=x.children(parent)
    parents={w.parent for w in tree}
    matches=[w for w in tree if w.id not in parents and area(w)]
    return matches[0] if len(matches)==1 else None


def copy_widget(x,w):
    x.click(w.x+w.width//2,w.y+w.height//2)
    x.key('Control_L','Home')
    x.key('Control_L','Shift_L','End')
    x.reset_clipboard()
    x.key('Control_L','c')
    return x.clipboard()


def history_leaf(x,main):
    # A single wide, tall leaf in the right-hand conversation pane.
    return text_leaf(x,main,lambda w:w.x>main.x+main.width*.16 and
                     w.width>main.width*.50 and w.height>main.height*.30)


def identify(x,main,yes,no):
    w=wait(lambda:history_leaf(x,main),'rendered conversation text')
    def current():
        try:
            text=copy_widget(x,w)
        except RuntimeError as exc:
            if 'clipboard' in str(exc):
                return False
            raise
        return yes in text and no not in text
    wait(current,'expected selected same-title conversation')


def menu(x,main,reading):
    # The actual native menubar row is the short, full-width direct child.
    bar,=[w for w in x.children(main) if w.parent==main.id and
          w.width==main.width and w.y==main.y and 12<=w.height<=60]
    x.click(bar.x+10,bar.y+bar.height//2)
    def posted():
        found=[w for w in x.windows() if w.id!=main.id and
               bar.y+bar.height-4 <= w.y <= bar.y+bar.height+6 and 14<=w.height<=150]
        return found[0] if len(found)==1 else None
    first=wait(posted,'first service menu')
    popup=None
    # Follow the real menubar, not its font-dependent label width. The
    # ordinary service has one entry, its neighboring archive has two.
    for dx in range(18,min(320,bar.width),8):
        x.move(bar.x+dx,bar.y+bar.height//2)
        second=posted()
        if second and second.id!=first.id and second.height>first.height*1.45:
            popup=second
            break
    qa.require(popup is not None,'neighboring two-action archive menu unavailable')
    x.click(popup.x+popup.width//2,popup.y+popup.height*(3 if reading else 1)//4)


def save_picker(x, main):
    menu(x,main,False)
    review=wait(lambda:x.window(REVIEW),'export review')
    # The two actual review choices occupy the bottom button row. Use
    # rightmost ("Save as"), avoiding absolute screen positions.
    tree=x.children(review)
    parents={w.parent for w in tree}
    buttons=[w for w in tree if w.id not in parents and w.y>=review.y+review.height*.65
             and w.width<review.width*.40 and w.height>=16]
    qa.require(len(buttons)==2 and buttons[0].y==buttons[1].y,'unexpected export review actions')
    button=max(buttons,key=lambda w:w.x)
    x.click(button.x+button.width//2,button.y+button.height//2)
    wait(lambda:x.window(SAVE),'stock save-file picker')


def choose(x,title,path=None):
    wait(lambda:x.window(title),'visible file picker')
    if path is None:
        x.key('Escape')
    else:
        # Tk has focused the filename entry. Replace its contents exactly.
        x.key('Home'); x.key('Shift_L','End'); x.type(str(path)); x.key('Return')
    wait(lambda:not x.window(title),'file picker closed')


def select_second_chat(x, main):
    # The sole tall/narrow leaf on the left is the actual conversation list.
    rail=wait(lambda:text_leaf(x,main,lambda w:w.x<main.x+main.width*.15 and
                      w.width<main.width*.40 and w.height>main.height*.30),'chat list')
    x.click(rail.x+rail.width//2,rail.y+7)
    x.key('Home'); x.key('Down')
    identify(x,main,B,A)


def exercise(root,binary,*,installed):
    env=qa.display(qa.isolated_environment(root))
    db=Path(env['HOME'])/'.local/share/dottttt/assistant.sqlite'
    db.parent.mkdir(mode=0o700,parents=True)
    chosen=root/'chosen'; chosen.mkdir(mode=0o700)
    archive=chosen/'main.json'; occupied=chosen/'keep.json'
    occupied.write_bytes(b'private synthetic sentinel'); occupied.chmod(0o600)
    keep=(occupied.stat().st_dev,occupied.stat().st_ino,occupied.read_bytes())
    # Read/write only our scratch profile. B is older, A will be selected on restart.
    seed_port=qa.free_port()
    with qa.application(binary,root,env,db,seed_port,'seed'):
        ids=[]
        for message in (B,A):
            thread=qa.request(seed_port,qa.BASE+'/threads',{'title':TITLE})['id']
            ids.append(thread)
            route=qa.BASE+'/threads/'+thread
            qa.request(seed_port,route,{'text':message})
        a=qa.request(seed_port,route)['messages']
        rows=[{'role':r['role'],'text':r['text']} for r in a]
        qa.require(all(r['role'] in ('user','assistant') for r in rows) and
                   [r['text'] for r in rows if r['role']=='user']==[A], 'unexpected fixture messages')
    with socket.socket() as sentinel, X11(env) as x:
        sentinel.bind(('127.0.0.1',0)); sentinel.listen(8); sentinel.setblocking(False)
        prefs=db.parent/'native-text-endpoint'; prefs.mkdir(mode=0o700)
        pref=prefs/('selection-v1-'+sha256(os.fsencode(db.name)).hexdigest()+'.json')
        pref.write_text(json.dumps({'version':1,'model':'qa-not-a-model','port':sentinel.getsockname()[1]})+'\n')
        pref.chmod(0o600); original=dump(db); pref_bytes=pref.read_bytes()
        def unchanged():
            qa.require(dump(db)==original and pref.read_bytes()==pref_bytes,
                       'archive changed stored SQLite contents or endpoint preference')
            try:
                connection,_=sentinel.accept()
            except BlockingIOError:
                return
            connection.close()
            raise RuntimeError('archive contacted saved one-message model endpoint')
        with native(binary,root,env,x,'export',installed) as main:
            identify(x,main,A,B)
            # Cancel both the product review and the stock system chooser.
            menu(x,main,False)
            wait(lambda:x.window(REVIEW),'export review')
            x.key('Escape'); wait(lambda:not x.window(REVIEW),'review canceled')
            save_picker(x,main); choose(x,SAVE); wait(lambda:not x.window(REVIEW),'picker canceled')
            qa.require(set(chosen.iterdir())=={occupied},'cancellation left a file')
            unchanged()
            save_picker(x,main); choose(x,SAVE,occupied)
            wait(lambda:not x.window(REVIEW),'existing-file refusal')
            qa.require(keep==(occupied.stat().st_dev,occupied.stat().st_ino,occupied.read_bytes())
                       and set(chosen.iterdir())=={occupied},'occupied target was replaced')
            unchanged()
            save_picker(x,main); choose(x,SAVE,archive)
            wait(lambda:archive.is_file() and not x.window(REVIEW),'new archive')
            qa.require(stat.S_IMODE(archive.stat().st_mode)==0o600 and not archive.is_symlink()
                       and set(chosen.iterdir())=={occupied,archive},'unexpected archive or permissions')
            raw=archive.read_bytes()
            qa.require(json.loads(raw)=={'format':'dottttt-chat-history','version':1,
                       'title':TITLE,'messages':rows} and all(v not in raw.decode() for v in (*ids,B)),
                       'archive does not match exactly the one selected conversation')
            unchanged()
        with native(binary,root,env,x,'read',installed) as main:
            identify(x,main,A,B)
            select_second_chat(x,main)
            menu(x,main,True)
            choose(x,OPEN,archive)
            viewer=wait(lambda:x.window(VIEW),'separate read-only archive window')
            view_text=wait(lambda:text_leaf(x,viewer,lambda w:w.width>viewer.width*.5 and
                            w.height>viewer.height*.30),'archive viewing area')
            displayed=copy_widget(x,view_text)
            expected=TITLE+'\n'+''.join(('用户' if r['role']=='user' else '助手')+'\n'
                                          +r['text']+'\n\n' for r in rows)
            qa.require(displayed.rstrip('\n')==expected.rstrip('\n'),'wrong read-only archive contents')
            x.key('End'); x.type('mutation93')
            qa.require(copy_widget(x,view_text)==displayed,'read-only viewer accepted typing')
            x.key('Escape'); wait(lambda:not x.window(VIEW),'viewer closed')
            identify(x,main,B,A)
            qa.require(archive.read_bytes()==raw,'viewing changed the archive')
            unchanged()
        unchanged()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--launch',type=Path,required=True)
    binary=parser.parse_args().launch
    qa.require(sys.platform=='linux' and os.geteuid()!=0,'unprivileged disposable Linux required')
    qa.require(binary==Path('/opt/dottttt/Dottttt') and binary.resolve(strict=True)==binary and
               binary.is_file() and os.access(binary,os.X_OK),'expected package-manager installed binary')
    with binary.open('rb') as file:
        qa.require(file.read(4)==b'\x7fELF','not a native ELF executable')
    qa.loopback_only_linux()
    home=Path.home()
    qa.require(home.resolve(strict=True)==home and home.is_relative_to('/tmp') and
               home.stat().st_uid==os.geteuid() and stat.S_IMODE(home.stat().st_mode)==0o700,
               'requires isolated private temporary home')
    with TemporaryDirectory(prefix='synthetic-archive-',dir=home) as value:
        exercise(Path(value),binary,installed=True)
    print('PASS: installed frozen archive controls')


if __name__=='__main__':
    main()
