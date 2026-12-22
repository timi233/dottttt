# Linux WebKitGTK: relay pairing and an unsent draft

Run from the checkout on a disposable Linux QA machine:

```sh
bash evidence/mobile/run_webkit_relay_draft.sh
```

Requires Python 3.10+, GTK 3, WebKitGTK 4.1 and GIO/GLib, OpenSSL with
`req -addext`, util-linux (unshare and mount), timeout, xauth, xdpyinfo and
either Xvfb or Xorg with the dummy driver. WebKit runtime libraries are loaded
directly: no browser download, Playwright or GI WebKit typelib is required.
If private user/network/mount namespaces, display or libraries are unavailable,
the command **fails** rather than running on the real network or desktop. It
does not install prerequisites. No host browser, certificate store, model or
existing user profile is used. The shared loopback preparation helper is called
with `--prepare-loopback` only (no inference).

The launcher uses a fresh network namespace with only loopback, a private tmpfs
and HOME, a read-only bind mount of the checkout, an authenticated private
display, and a bounded deadline. A fresh TLS leaf is accepted only in the
ephemeral WebKit context for 127.0.0.1. The real production pair/chat pages,
coordinator page configuration, request parser and consent/session store are
used. The test exercises:

* An actual WebKit view shows the pairing form and comparison code. Matching
  owner approval enables redemption, not conversation access. A separate
  synthetic desktop grant enables the existing same-thread composer.
* Browser POSTs carry the expected same-origin origin/metadata and send no
  referrer beyond the origin. Anonymous control requests with a null or a
  different origin are refused before dispatch. No cookies, raw headers, invite
  values or bodies are recorded.
* On a synthetic offline indication **and** an interrupted relay, an explicit
  send probes but does not submit the original draft. The exact text remains
  editable and the desktop mailbox stays idle. Reconnection alone does not
  send. One subsequent explicit send delivers the *edited* text exactly once.
* Other-host traffic cannot leave the namespace. Loaded chat-page resource
  entries are additionally checked against the page's origin. The run reports
  success only after all assertions complete; absence of a browser is not a pass.

This is isolated Linux WebKitGTK, not iOS Safari, a physical phone, real radio
loss or end-to-end device trust. The desktop grant, mailbox exchange, offline
signal and transport interruption are fixtures. Only this browser-to-relay leg
is exercised, not desktop mTLS, real model inference or production installation.
