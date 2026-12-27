"""Ordinary Edge first offline send, using the actual served page and storage.

This driver does not import any product code or mount a special host. It can
target the installed EXE's verified, reopened private-local test workspace or
an independent source fixture. The fault is at the Chromium *response* stage,
not route.fetch()/a second POST; HTTP status 200 has already been received.
"""
from contextlib import closing
from dataclasses import dataclass
import http.client
import json
import re
from time import monotonic
from uuid import UUID

BASE = "/api/assistant"
FIRST = BASE + "/first-offline-turn"
OFFLINE = "当前未配置本机模型。这条消息已保存在本对话中，但没有生成模型回答。你仍可手动管理记忆、提醒和草稿。"
COMMON = "Synthetic installed independent first-offline acceptance "
RAW_OK = "  " + COMMON + "first genuine pair  \n"
RAW_LOST = "  " + COMMON + "committed lost receipt  \n"
LATER = "Later unsent independent draft"
ID = re.compile(r"[0-9a-f]{32}\Z")
GATE_SECONDS = 5


@dataclass(frozen=True)
class Evidence:
    epoch: str
    operation: str
    thread: dict
    turn: dict
    messages: tuple


def read_api(port, path):
    with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=GATE_SECONDS)) as conn:
        conn.request("GET", path)
        response = conn.getresponse()
        assert response.status == 200, "ordinary local GET did not return 200"
        return json.loads(response.read())


def exact_receipt(body, payload, expected):
    assert set(payload) == {"operation_id", "title", "text", "timezone", "epoch"}
    op = UUID(payload["operation_id"])
    assert op.version == 4 and str(op) == payload["operation_id"]
    thread_id = op.hex[:12] + "8" + op.hex[13:]
    assert payload["text"] == expected and payload["title"] == expected[:36].strip()
    assert ID.fullmatch(payload["epoch"])
    assert set(body) == {"status", "operation_id", "epoch", "thread", "turn", "messages"}
    assert (body["status"], body["operation_id"], body["epoch"]) == ("complete", str(op), payload["epoch"])
    t, v = body["thread"], body["turn"]
    assert (t["id"], t["title"]) == (thread_id, payload["title"])
    assert (v["id"], v["thread_id"], v["state"], v["attempts"], v["retryable"], v["lease_until"]) == (
        str(op), thread_id, "complete", 1, False, None)
    assert v["created_at"] == v["updated_at"] == t["created_at"] and "origin" not in v
    u, a = body["messages"]
    assert [u, a] == [v["user_message"], v["assistant_message"]]
    assert ID.fullmatch(u["id"]) and ID.fullmatch(a["id"]) and u["id"] != a["id"]
    assert (u["role"], u["text"], a["role"], a["text"]) == ("user", expected, "assistant", OFFLINE)
    assert all(m["thread_id"] == thread_id and m["created_at"] == t["created_at"] for m in (u, a))
    return Evidence(payload["epoch"], str(op), t, v, (u, a))


def new_draft(page, raw, existing):
    from playwright.sync_api import expect

    assert ID.fullmatch(existing)
    row = page.locator(f'#threads button[data-thread-id="{existing}"]')
    row.click()
    expect(row).to_have_attribute("aria-current", "true")
    # A real user-visible R80 entry, no JavaScript select(null), mocked
    # overview, local-storage editing, or API thread creation.
    draft = page.locator("#newDraft")
    expect(draft).to_be_visible()
    expect(draft).to_be_enabled()
    draft.click()
    expect(row).to_have_attribute("aria-current", "false")
    expect(page.locator("#messages .bubble")).to_have_count(0)
    expect(page.locator("#firstOfflineSend")).to_be_visible()
    expect(page.locator("#firstOfflineSend")).to_be_enabled()
    page.locator("#prompt").fill(raw)


def shown_pair(page, started, text, editor):
    # Require the actual rendered pair and unchanged/cleared editor within
    # the original combined five-second bound; not merely a quick HTTP ack.
    remaining = int((GATE_SECONDS - (monotonic() - started)) * 1000)
    assert remaining > 0, "first offline receipt exceeded the original five-second gate"
    page.wait_for_function("""({text, offline, editor}) => {
      const m = [...document.querySelectorAll('#messages .bubble p')];
      return m.length === 2 && m[0].textContent === text && m[1].textContent === offline &&
        document.querySelector('#prompt').value === editor &&
        document.querySelector('#firstOfflineRecovery').hidden;
    }""", arg={"text": text, "offline": OFFLINE, "editor": editor}, timeout=remaining)
    elapsed = monotonic() - started
    assert elapsed <= GATE_SECONDS, "first offline rendered receipt exceeded five seconds"
    return elapsed


def exercise(browser, port, existing, *, label):
    from playwright.sync_api import expect

    home = f"http://127.0.0.1:{port}"
    url = home + FIRST
    snapshot = read_api(port, BASE)
    old_rows = {r["id"]: r for r in snapshot["threads"]}
    assert existing in old_rows and bool(old_rows)
    assert snapshot["first_offline_turn_enabled"] is True and snapshot["model_enabled"] is False
    epoch = snapshot["memory_create_epoch"]
    assert ID.fullmatch(epoch)
    old_history = read_api(port, BASE + "/threads/" + existing)["messages"]
    context = browser.new_context(viewport={"width": 390, "height": 780})
    page = context.new_page()
    posts, reads, errors = [], [], []
    def observed(req):
        if req.url.startswith(home + "/"):
            if req.method == "POST":
                posts.append((req.url, req.post_data_json))
            elif req.method == "GET" and req.url.startswith(url + "/"):
                reads.append(req.url)
    page.on("request", observed)
    page.on("pageerror", lambda _: errors.append("page error"))
    try:
        page.goto(home + "/assistant")
        new_draft(page, RAW_OK, existing)
        assert posts == [] and reads == []
        start = monotonic()
        with page.expect_response(lambda r: r.url == url and r.request.method == "POST",
                                  timeout=GATE_SECONDS * 1000) as committed:
            page.locator("#firstOfflineSend").press("Enter", timeout=GATE_SECONDS * 1000)
        elapsed = shown_pair(page, start, RAW_OK.strip(), "")
        response = committed.value
        assert response.status == 200
        assert [p for p, _ in posts] == [url] and reads == []
        one = exact_receipt(response.json(), posts[0][1], RAW_OK.strip())
        assert one.epoch == epoch and one.thread["id"] not in old_rows
        expect(page.locator(f'#threads button[data-thread-id="{one.thread["id"]}"]')).to_have_attribute(
            "aria-current", "true")
        expect(page.locator("#firstOfflineSend")).to_be_hidden()

        new_draft(page, RAW_LOST, existing)
        assert len(posts) == 1 and not reads
        paused = []
        # CDP response-stage interception sees the actual browser request's
        # HTTP 200 *after* the server returned its committed receipt. Drop it
        # in Chromium, never route.fetch() and never a surrogate request.
        cdp = context.new_cdp_session(page)
        def drop(event):
            paused.append((event["request"]["url"], event["request"]["method"], event.get("responseStatusCode")))
            cdp.send("Fetch.failRequest", {"requestId": event["requestId"], "errorReason": "ConnectionReset"})
        cdp.on("Fetch.requestPaused", drop)
        cdp.send("Fetch.enable", {"patterns": [{"urlPattern": url, "requestStage": "Response"}]})
        try:
            page.locator("#firstOfflineSend").press("Enter", timeout=GATE_SECONDS * 1000)
            expect(page.locator("#firstOfflineStatus")).to_contain_text("没有确认是否已保存", timeout=5000)
            assert paused == [(url, "POST", 200)], "the actual committed response was not dropped exactly once"
        finally:
            cdp.send("Fetch.disable")
            cdp.detach()
        expect(page.locator("#firstOfflineRecovery")).to_be_visible()
        expect(page.locator("#send")).to_be_disabled()
        expect(page.locator("#prompt")).to_have_value(RAW_LOST)
        assert [p for p, _ in posts] == [url, url] and not reads
        payload = posts[1][1]
        # User can edit after loss; verifying the original must not erase the
        # later draft or re-send either text via the hotkey.
        page.locator("#prompt").fill(LATER)
        page.locator("#prompt").press("Control+Enter")
        expect(page.locator("#firstOfflineCheck")).to_be_enabled()
        page.locator("#firstOfflineDetails summary").click()
        page.wait_for_function("(raw) => document.querySelector('#firstOfflineOriginal').textContent === raw",
                               arg=RAW_LOST, timeout=5000)
        assert [p for p, _ in posts] == [url, url] and not reads
        exact = url + "/" + payload["epoch"] + "/" + payload["operation_id"]
        start = monotonic()
        with page.expect_response(lambda r: r.url == exact and r.request.method == "GET",
                                  timeout=GATE_SECONDS * 1000) as checked:
            page.locator("#firstOfflineCheck").click(timeout=GATE_SECONDS * 1000)
        recovered = shown_pair(page, start, RAW_LOST.strip(), LATER)
        assert checked.value.status == 200
        two = exact_receipt(checked.value.json(), payload, RAW_LOST.strip())
        expect(page.locator(f'#threads button[data-thread-id="{two.thread["id"]}"]')).to_have_attribute(
            "aria-current", "true")
        assert [p for p, _ in posts] == [url, url] and reads == [exact]
        assert two.epoch == epoch and one.operation != two.operation
        assert len({m["id"] for e in (one, two) for m in e.messages}) == 4
        assert one.thread["title"] == two.thread["title"]  # Homonyms never identify a conversation.
        latest = read_api(port, BASE)
        expected_ids = {one.thread["id"], two.thread["id"]}
        new_rows = {r["id"]: r for r in latest["threads"]}
        assert len(expected_ids) == 2 and not expected_ids & old_rows.keys()
        assert set(new_rows) == set(old_rows) | expected_ids
        assert all(new_rows[k] == v for k, v in old_rows.items())
        for e in (one, two):
            assert new_rows[e.thread["id"]] == e.thread
            history = read_api(port, BASE + "/threads/" + e.thread["id"])["messages"]
            assert history == list(e.messages)
        assert read_api(port, BASE + "/threads/" + existing)["messages"] == old_history
        assert latest["model_enabled"] is False and latest["memory_create_epoch"] == epoch
        assert [p for p, _ in posts] == [url, url] and reads == [exact] and not errors
        print(f"{label}: first offline visible {elapsed:.3f}s, exact manual receipt {recovered:.3f}s (5.000s each); "
              "2 user-initiated POSTs, 2 distinct same-title pairs, 1 lost response, 1 manual GET, 0 replay.")
        return one, two
    finally:
        context.close()


def verify_sqlite(read, evidence):
    """After the real service exits: match the persisted identities, not titles."""
    assert len(evidence) == 2
    for e in evidence:
        ident = e.thread["id"]
        assert read.execute("SELECT id,title,created_at FROM assistant_threads WHERE id=?", (ident,)).fetchall() == [
            (ident, e.thread["title"], e.thread["created_at"])]
        assert read.execute("SELECT id,thread_id,role,text,created_at FROM assistant_messages "
                            "WHERE thread_id=? ORDER BY rowid", (ident,)).fetchall() == [
            tuple(m[key] for key in ("id", "thread_id", "role", "text", "created_at")) for m in e.messages]
        assert read.execute("SELECT id,thread_id,user_message_id,assistant_message_id,state,attempts,lease_until "
                            "FROM assistant_turn_operations WHERE thread_id=?", (ident,)).fetchall() == [
            (e.operation, ident, e.messages[0]["id"], e.messages[1]["id"], "complete", 1, None)]
        for table in ("assistant_mobile_turn_origins", "assistant_native_turn_origins"):
            assert read.execute(f"SELECT COUNT(*) FROM {table} WHERE operation_id=?", (e.operation,)).fetchone() == (0,)
        assert read.execute("SELECT COUNT(*) FROM assistant_local_proposals WHERE thread_id=?", (ident,)).fetchone() == (0,)
