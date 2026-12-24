"""Only a disposable synthetic UI worker. Never start/connect to a model."""
import json
import os
from pathlib import Path
import resource
import subprocess
import sys
import time
import traceback
from unittest.mock import patch
from weakref import ref

from native_attachment_review import isolated
import unix_launcher

NAME = 'process-proof-artificial-peer'


def slate(number):
    code = 'ART-' + str(7810 + number)
    question = f'Which confirmed display ticket belongs to exhibit {number}?'
    files = (('overview.txt', f'Exhibit {number}.\nDraft ticket: DRAFT-{number}.\n'),
             ('signoff.txt', f'Exhibit {number}.\nConfirmed ticket: {code}\n'),
             ('timing.txt', f'Exhibit {number}.\nDisplay opens at noon.\n'))
    return question, files, code


def save(folder, name, value):
    with (folder / name).open('x', encoding='utf-8') as stream:
        json.dump(value, stream, ensure_ascii=False)
        stream.flush()
        os.fsync(stream.fileno())


def settle_modal(root, action):
    end = time.monotonic() + 3
    def poll():
        if time.monotonic() > end:
            raise AssertionError('synthetic modal did not settle')
        if not action():
            root.after(15, poll)
    root.after(20, poll)


def select_files(root, paths):
    def accept():
        tk = root.tk
        name = '.__tk_filedialog'
        field = name + '.contents.f2.ent'
        if not int(tk.call('winfo', 'exists', field)):
            return False
        assert tk.call('wm', 'title', name) == '加入这条消息的原始文件'
        tk.call(field, 'delete', 0, 'end')
        tk.call(field, 'insert', 0, tuple(str(p) for p in paths))
        tk.call(name + '.contents.f2.ok', 'invoke')
        return True
    settle_modal(root, accept)


def save_settings(app, port):
    menu = app.root.nametowidget(str(app.root.cget('menu')))
    local = app.root.nametowidget(str(menu.entrycget(menu.index('本机服务'), 'menu')))
    local.invoke(local.index('本机模型设置…'))
    d = app._product_attachment_controls._dialog
    assert d.window.title() == '本机模型设置' and not d.enabled.get()
    d.toggle.invoke()
    d.name_field.insert(0, NAME)
    d.port_field.delete(0, 'end')
    d.port_field.insert(0, str(port))
    next(b for b in d.review_choices if b.cget('value') == 'gbnf').invoke()
    d.check_button.invoke()
    assert not d.save_button.instate(['disabled'])
    def agree():
        for window in (str(d.window) + '.__tk__messagebox', '.__tk__messagebox'):
            if int(app.root.tk.call('winfo', 'exists', window + '.yes')):
                assert app.root.tk.call('wm', 'title', window) == '确认下次启动设置'
                app.root.tk.call(window + '.yes', 'invoke')
                return True
        return False
    settle_modal(app.root, agree)
    d.save_button.invoke()
    assert '已保存' in d.detail.get()
    d.close()


def run(folder, phase, n, port):
    from hashlib import sha256
    assert isolated(int(os.environ['DOT_TEST_REVIEW_PARENT_NETNS_FD']))
    assert phase in ('settings', 'exercise', 'reopen', 'fatal', 'fatal-before-consent')
    assert 1 <= n <= 18 and folder.is_dir() and folder.stat().st_mode & 0o077 == 0
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    question, files, value = slate(n)
    paths = [folder / name for name, _ in files]
    assert all(p.read_text() == s for p, (_, s) in zip(paths, files))
    old = json.loads((folder / 'visible.json').read_text()) if phase == 'reopen' else {}
    step = 0
    tid = task = None

    def drive(app):
        nonlocal step, tid, task
        if not app.snapshot or app.active:
            return False
        assert not app.snapshot['model_enabled']
        if phase == 'settings':
            save_settings(app, port)
            return True
        entry = app._product_attachment_entry
        if phase == 'reopen':
            if step == 0:
                if app.chat_id != old['thread']:
                    app.activate(old['thread'])
                    return False
                if app.attachment_history_rows != ((old['task'], 'complete'),):
                    return False
                if not app.attachment_history_open:
                    app.attachment_history_button.invoke()
            elif step == 1:
                if not entry.button.winfo_viewable():
                    return False
                entry.button.invoke()
            else:
                if entry.reader is None:
                    return False
                status = entry.reader.get('1.0', 'end-1c')
                assert '已收到过这批附件的结果' in status and value not in status
                assert not entry.allow_button.winfo_ismapped()
                save(folder, 'reopened.json', {'pid': os.getpid(), 'status': status})
                return True
        elif step == 0:
            with patch('tkinter.simpledialog.askstring', return_value=f'合成展签 {n}'):
                app.new_button.invoke()
        elif step == 1:
            if not app.chat_id:
                return False
            tid = app.chat_id
            select_files(app.root, paths)
            app.attach_button.invoke()
        elif step == 2:
            if app.attachment_list.size() != len(files):
                return False
            app.compose.insert('1.0', question)
            app.send_button.invoke()
        elif step == 3:
            rows = app.attachment_history_rows
            if not rows or rows[0][1] != 'complete':
                return False
            assert len(rows) == 1
            task = rows[0][0]
            if not app.attachment_history_open:
                app.attachment_history_button.invoke()
        elif step == 4:
            if not entry.button.winfo_viewable():
                return False
            entry.button.invoke()
        elif step == 5:
            if entry.dialog is None or not entry.allow_button.winfo_ismapped():
                return False
            original = entry.reader.get('1.0', 'end-1c')
            assert NAME in original and question in original and '本机语法约束' in original
            block = '\n'.join(f'{i}. {name}\nSHA-256  {sha256(data.encode()).hexdigest()}'
                              for i, (name, data) in enumerate(files, 1))
            assert block in original and not (folder / 'post.json').exists()
            review = {'thread': tid, 'task': task, 'pid': os.getpid(),
                      'question_sha256': sha256(question.encode()).hexdigest(),
                      'manifest': [[name, sha256(data.encode()).hexdigest()] for name, data in files]}
            if phase == 'fatal-before-consent':
                # Actual consent panel is visible and bound to all originals,
                # but neither permission nor a wire request has been made.
                assert not (folder / 'consent.json').exists()
                desc = subprocess.Popen([sys.executable, '-BS', '-c', 'import time;time.sleep(60)'],
                                        close_fds=True)
                save(folder, 'fatal.json', {**review, 'phase': 'before-consent',
                                            'pgid': os.getpgrp(), 'descendant': desc.pid})
                os.abort()
            save(folder, 'consent.json', review)
            entry.allow_button.invoke()
        else:
            if phase == 'fatal':
                # Record the synthetic descendant for the external supervisor. Abort only
                # after the external peer has independently recorded the irreversible POST.
                if not (folder / 'post.json').exists():
                    return False
                desc = subprocess.Popen([sys.executable, '-BS', '-c', 'import time;time.sleep(60)'],
                                        close_fds=True)
                save(folder, 'fatal.json', {'pgid': os.getpgrp(), 'pid': os.getpid(),
                                            'phase': 'after-post', 'descendant': desc.pid})
                os.abort()
            if entry.reader is None:
                return False
            text = entry.reader.get('1.0', 'end-1c')
            if not text.endswith('本次已结束，不会自动重发。'):
                return False
            assert entry.reader.winfo_ismapped() and value in text and '附件 2 第 2 行' in text
            save(folder, 'visible.json', {'thread': tid, 'task': task, 'view': text, 'pid': os.getpid()})
            return True
        step += 1
        return False

    # A different OS process owns every interpreter lifetime. No patched
    # service, model, authority, or projection. The observer only drives native controls.
    errors = []
    original_window = unix_launcher._window
    def observe(root, port, **kwargs):
        app = original_window(root, port, **kwargs)
        owner = ref(root)
        def failed(*err):
            errors.append(''.join(traceback.format_exception(*err)))
            owner().quit()
        root.report_callback_exception = failed
        def poll():
            if drive(app):
                owner().tk.call(owner().protocol('WM_DELETE_WINDOW'))
            else:
                owner().after(20, callback())
        callback = ref(poll)
        root.after(40, poll)
        return app
    with patch.object(unix_launcher, '_window', observe):
        rc = unix_launcher.main(['--db', str(folder / 'workbench.sqlite'), '--port', '0'])
    if errors:
        raise AssertionError(errors[0])
    assert rc == 0
    save(folder, f'{phase}-exit.json', {'pid': os.getpid(), 'pgid': os.getpgrp(), 'rc': rc})


if __name__ == '__main__':
    run(Path(sys.argv[1]), sys.argv[2], int(sys.argv[3]), int(sys.argv[4]))
