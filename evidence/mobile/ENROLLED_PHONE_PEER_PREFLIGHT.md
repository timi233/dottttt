# Independent native-phone peer preflight (not a browser or handset grant)

The phone/native client must be configured independently of the endpoint
it is about to connect to. The trusted owner supplies the exact enrolled
DNS HTTPS origin (with a fixed explicit port), its singleton private IPv4
name binding, the expected local phone and desktop peer addresses, and
the expected **desktop server** leaf and issuer SHA-256 digests.
The enrolled phone certificate/issuer pins are separate identities.
Do not learn server pins from a first connection or trust a wildcard SAN,
an IP guessed from an HTTP header, guessed DNS, localhost fallback or CN.

`mobile_enrolled_phone_peer.prepare_enrolled_desktop_peer` receives an
already configured strict client SSLContext. It requires a native explicit
opt-in, exactly one independently pinned CA, TLS 1.3, server hostname
verification with Common Name fallback disabled and no key logging.
The trusted native caller owns that context exclusively and must prepare it
before the actual client handshake, never mutating it in between. This
helper neither loads certificates/keys nor creates, connects, resolves or
configures a socket. No operating-system trust-store setting or browser
exception is made.

For **each actual fresh native TLS connection**, verify the real client's
context, TLS version and nonresumed handshake, SNI, exact local/peer IPv4
and port, server leaf fingerprint, exact DNS SAN and current certificate
dates before passing any private HTTP data. A different context object or
changed CA/hostname checks is refused. A positive result records only the
observed native TLS peer. It neither supplies the desktop-side enrolled
handset proof nor grants history, SEND or model context. Do not reuse such
a result as authority on another connection, a browser page or another
client. The enrolled desktop listener has its own independent endpoint,
interface, certificate, source-peer, pairing and scoped release checks.

The opt-in synthetic `loopback_rehearsal=True` configuration is restricted
to exactly 127.0.0.1 on both ends and yields **loopback_rehearsal**, never a
private endpoint observation. A real private selection requires distinct
canonical RFC1918 addresses and exact mapping. Even a verified real private
native socket is not proof of a physical device or standard Safari trust.
The preparation result alone is not a socket or route observation.

In isolated synthetic testing, the actual TLS handshake and peer comparison
prove only loopback. Wrong independently pinned leaf, wrong origin, wildcard
certificate accepted by an otherwise strict TLS client, extra CA trust,
weakened verification, wrong context and trying to claim a private address
with an actual loopback socket all fail closed. Run
`test_mobile_enrolled_phone_peer` only with the repository's disposable
loopback evidence harness. A non-loopback peer requires an independently
approved private test environment and remains a separate acceptance gate.
