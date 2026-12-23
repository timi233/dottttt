"""External X11 fixture controls. Only window metadata, normal input & explicit clipboard.

Call qa.display() before construction; no Tk remote evaluation, accessibility
hooks, product imports, in-process callbacks or global desktop fixture.
"""
import ctypes as C
from dataclasses import dataclass
import os
import sys
import time

from frozen_unix_acceptance import loopback_only_linux, require

U, L, I, P = C.c_ulong, C.c_long, C.c_int, C.c_void_p
up, ip = C.POINTER(U), C.POINTER(I)


class XError(C.Structure):
    _fields_ = [('type',I),('display',P),('resource',U),('serial',U),
                ('code',C.c_ubyte),('request',C.c_ubyte),('minor',C.c_ubyte)]


class Attributes(C.Structure):
    _fields_ = [(k,I) for k in ('x','y','width','height','border','depth')] + [
        ('visual',P),('root',U),('class_',I),('bit_gravity',I),('win_gravity',I),
        ('backing_store',I),('backing_planes',U),('backing_pixel',U),('save_under',I),
        ('colormap',U),('map_installed',I),('map_state',I),('all_event_masks',L),
        ('your_event_mask',L),('do_not_propagate_mask',L),('override_redirect',I),('screen',P)]


@dataclass(frozen=True)
class W:
    id: int
    parent: int
    x: int
    y: int
    width: int
    height: int
    title: str = ''


class X11:
    def __init__(self, env):
        require(sys.platform == 'linux', 'Linux private display required')
        loopback_only_linux()
        require(env.get('DISPLAY') and env.get('XAUTHORITY') and
                all(env[k] == os.environ.get(k) for k in ('DISPLAY','XAUTHORITY')),
                'fixture display and cookie must match verified environment')
        self.lib = C.CDLL('libX11.so.6')
        self.xt = C.CDLL('libXtst.so.6')
        def fn(name, result, *args, lib=None):
            call = getattr(lib or self.lib, name)
            call.restype, call.argtypes = result, args
            return call
        self._close = fn('XCloseDisplay',I,P)
        self._free = fn('XFree',I,P)
        self._tree = fn('XQueryTree',I,P,U,up,up,C.POINTER(up),C.POINTER(C.c_uint))
        self._attrs = fn('XGetWindowAttributes',I,P,U,C.POINTER(Attributes))
        self._translate = fn('XTranslateCoordinates',I,P,U,U,I,I,ip,ip,up)
        self._atom = fn('XInternAtom',U,P,C.c_char_p,I)
        self._property = fn('XGetWindowProperty',I,P,U,U,L,L,I,U,up,ip,up,up,C.POINTER(P))
        self._keysym = fn('XStringToKeysym',U,C.c_char_p)
        self._keycode = fn('XKeysymToKeycode',C.c_ubyte,P,U)
        self._key = fn('XTestFakeKeyEvent',I,P,C.c_uint,I,U,lib=self.xt)
        self._move = fn('XTestFakeMotionEvent',I,P,I,I,I,U,lib=self.xt)
        self._button = fn('XTestFakeButtonEvent',I,P,C.c_uint,I,U,lib=self.xt)
        xtquery = fn('XTestQueryExtension',I,P,ip,ip,ip,ip,lib=self.xt)
        self._sync = fn('XSync',I,P,I)
        self._focus = fn('XSetInputFocus',I,P,U,I,U)
        self._owner = fn('XGetSelectionOwner',U,P,U)
        self._set_owner = fn('XSetSelectionOwner',I,P,U,U,U)
        self._convert = fn('XConvertSelection',I,P,U,U,U,U,U)
        self._delete = fn('XDeleteProperty',I,P,U,U)
        self._destroy = fn('XDestroyWindow',I,P,U)
        self.d = fn('XOpenDisplay',P,C.c_char_p)(env['DISPLAY'].encode('ascii'))
        require(self.d, 'private X display unavailable')
        self.root = fn('XDefaultRootWindow',U,P)(self.d)
        boxes=[I() for _ in range(4)]
        require(xtquery(self.d, *(C.byref(v) for v in boxes)), 'XTEST extension not advertised')
        # A never-mapped window solely to receive user-visible clipboard text.
        # Tk may replace a child between QueryTree and attribute lookup. The
        # default Xlib handler terminates the process on a normal unmap race.
        # Tolerate only vanished windows for read-only metadata requests here;
        # all bad input/focus/resource/clipboard operations still fail the run.
        self._fatal = None
        self._vanished = 0
        self._metadata = False
        self._set_handler = fn('XSetErrorHandler',P,P)
        @C.CFUNCTYPE(I,P,C.POINTER(XError))
        def handler(d,event):
            e=event.contents
            if (d==self.d and self._metadata and e.code in (3,9) and
                    e.request in (3,14,15,20,40)):  # attributes/geometry/tree/property/translate
                self._vanished+=1
            elif self._fatal is None:
                self._fatal=(e.code,e.request,e.minor)
            return 0
        self._handler=handler
        self._old_handler=self._set_handler(C.cast(handler,P))
        self.receiver = fn('XCreateSimpleWindow',U,P,U,I,I,C.c_uint,C.c_uint,C.c_uint,U,U)(
            self.d,self.root,0,0,1,1,0,0,0)

    def __enter__(self):
        return self

    def __exit__(self,*_):
        try:
            self._destroy(self.d,self.receiver)
            self._close(self.d)
        finally:
            self._set_handler(self._old_handler)
        self._check()

    def _check(self):
        require(self._fatal is None,'fixture X11 protocol error '+str(self._fatal))

    def _prop(self, wid, key):
        atom = self._atom(self.d,key.encode(),False)
        kind, fmt, n, rest, data = U(),I(),U(),U(),P()
        rc = self._property(self.d,wid,atom,0,65536,False,0,C.byref(kind),C.byref(fmt),
                            C.byref(n),C.byref(rest),C.byref(data))
        try:
            if rc == 0 and kind.value and fmt.value == 8 and not rest.value:
                return C.string_at(data,n.value)
        finally:
            if data:
                self._free(data)

    def _direct(self,wid):
        self._metadata=True
        try:
            return self._snapshot(wid)
        finally:
            self._metadata=False
            self._check()

    def _snapshot(self, wid):
        root,parent,children,count = U(),U(),up(),C.c_uint()
        before=self._vanished
        if not self._tree(self.d,wid,C.byref(root),C.byref(parent),C.byref(children),C.byref(count)):
            require(self._vanished>before,'cannot read fixture window tree')
            return []
        try:
            require(count.value <= 2000,'unexpected fixture child count')
            ids = list(children[:count.value]) if count.value else []
        finally:
            if children:
                self._free(children)
        result=[]
        for child in ids:
            a = Attributes()
            if not self._attrs(self.d,child,C.byref(a)) or a.map_state != 2:
                continue
            x,y,sub=I(),I(),U()
            if not self._translate(self.d,child,self.root,0,0,C.byref(x),C.byref(y),C.byref(sub)):
                continue
            title = (self._prop(child,'_NET_WM_NAME') or self._prop(child,'WM_NAME') or b'') if wid==self.root else b''
            result.append(W(child,wid,x.value,y.value,a.width,a.height,title.decode('utf-8','replace')))
        return result

    def windows(self):
        return self._direct(self.root)

    def window(self,title):
        found=[w for w in self.windows() if w.title == title]
        require(len(found) <= 1,'ambiguous fixture window: '+title)
        return found[0] if found else None

    def children(self, win):
        stack=[win.id]; result=[]
        while stack:
            more=self._direct(stack.pop())
            result.extend(more)
            require(len(result) < 2000,'unexpected fixture tree')
            stack.extend(w.id for w in more)
        return result

    def focus(self,win):
        self._focus(self.d,win.id,1,0)
        self._sync(self.d,False)
        self._check()

    def move(self,x,y):
        require(self._move(self.d,-1,int(x),int(y),0),'XTest pointer motion unavailable')
        self._sync(self.d,False)
        self._check()
        time.sleep(.065)

    def click(self,x,y):
        require(self._move(self.d,-1,int(x),int(y),0) and self._button(self.d,1,True,0)
                and self._button(self.d,1,False,0),'XTest pointer input unavailable')
        self._sync(self.d,False)
        self._check()
        time.sleep(.065)

    def key(self,*keys):
        codes=[]
        for name in keys:
            code=self._keycode(self.d,self._keysym(name.encode('ascii')))
            require(code,'invalid fixture keysym: '+name)
            codes.append(code)
        for pressed, sequence in ((True,codes),(False,reversed(codes))):
            for code in sequence:
                require(self._key(self.d,code,pressed,0),'XTest keyboard input unavailable')
        self._sync(self.d,False)
        self._check()
        time.sleep(.026)

    def type(self,text):
        # Deliberately only unambiguous US-fixture keys, never shell input.
        names={'/':'slash','.':'period',' ':'space','-':'minus','_':'minus',':':'semicolon'}
        for ch in text:
            require(ch.isascii() and (ch.isalnum() or ch in names),'unsupported fixture character')
            key=names.get(ch,ch.lower())
            self.key(*(['Shift_L',key] if ch.isupper() or ch in '_:' else [key]))

    def reset_clipboard(self):
        # Only on the isolated fixture display. Releasing the previous
        # synthetic copy prevents a failed Ctrl+C from reusing old evidence.
        selection=self._atom(self.d,b'CLIPBOARD',False)
        self._set_owner(self.d,selection,0,0)
        self._sync(self.d,False)
        self._check()
        require(not self._owner(self.d,selection),'unable to reset fixture clipboard')

    def clipboard(self):
        atom=lambda name:self._atom(self.d,name.encode(),False)
        selection = atom('CLIPBOARD')
        require(self._owner(self.d,selection),'no clipboard owner for selected fixture text')
        prop='DOTTTTT_QA_READ_CLIPBOARD'
        self._delete(self.d,self.receiver,atom(prop))
        self._convert(self.d,selection,atom('UTF8_STRING'),atom(prop),self.receiver,0)
        self._sync(self.d,False)
        self._check()
        deadline=time.monotonic()+2
        while time.monotonic()<deadline:
            raw=self._prop(self.receiver,prop)
            if raw is not None:
                return raw.decode('utf-8')
            time.sleep(.025)
        raise RuntimeError('fixture did not expose selected text as UTF-8')
