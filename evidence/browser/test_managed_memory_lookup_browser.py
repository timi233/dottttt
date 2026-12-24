"""Owner Web managed-memory UX via the ordinary app and exact persisted API.

Run: CHROME=/path/to/chromium PYTHONPATH=. python -B evidence/browser/test_managed_memory_lookup_browser.py
All records are synthetic; one loopback provider records calls (lookup must make none).
"""
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
import os

from playwright.sync_api import expect, sync_playwright

from test_memory_snapshot_browser import (
    BASE, NOTES, DesktopClient, application, change_memory, recording_model,
)


LABEL = "来信称呼"
OTHER = "排版约定"
UNSET = "饮品偏好"
BROKEN = "待整理"
VALUE = '<b>合成称呼</b>，第二段 & "原文"'
EDIT_VALUE = "合成新称呼-B42"
OTHER_VALUE = "合成排版-C31"
CONTROL = "/assistant"


def tagged(label, value):
    return f"记忆[{label}]：{value}"


@contextmanager
def opened(browser, port, width=1440, *, hold_label=None):
    origin = f"http://127.0.0.1:{port}"
    context = browser.new_context(viewport={"width": width, "height": 900})
    outside, errors, sent = [], [], []

    def guard(route):
        if route.request.url.startswith(origin + "/"):
            route.continue_()
        else:
            outside.append(route.request.url)
            route.abort()

    context.route("**/*", guard)
    if hold_label:
        # Pause only JSON delivery to the page after the real response has
        # completed. A late parsed body can outlive transport cancellation.
        context.add_init_script(
            """(() => {
              const fetchReal = window.fetch.bind(window);
              window.deferNoteBody = false;
              window.lookupBodies = [];
              window.fetch = (resource, init) => fetchReal(resource, init).then(response => {
                if (resource !== '/api/assistant/memory' || !window.deferNoteBody ||
                    JSON.parse(init.body)?.lookup !== HOLD_LABEL) return response;
                const jsonReal = response.json.bind(response);
                response.json = async () => {
                  const body = await jsonReal();
                  return new Promise(resolve => window.lookupBodies.push(() => resolve(body)));
                };
                return response;
              });
            })();""".replace("HOLD_LABEL", repr(hold_label))
        )
    page = context.new_page()
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("request", lambda r: sent.append((r.method, r.url[len(origin):], r.post_data_json))
            if r.method == "POST" and r.url.startswith(origin + "/") else None)
    try:
        response = page.goto(origin + CONTROL)
        assert response.status == 200
        expect(page.locator("#mode")).to_have_text("本机模型")
        page.locator("#memPanel summary").click()
        expect(page.get_by_role("heading", name="查已保存的记忆")).to_be_visible()
        yield page, sent
        assert not outside and not errors, (outside, errors)
    finally:
        context.close()


def enter(page, label, *, by_click=False):
    field = page.get_by_role("textbox", name="完整标签")
    field.fill(label)
    if by_click:
        page.get_by_role("button", name="查记忆").click()
    else:
        field.press("Enter")
    expect(field).to_be_focused()


def result(page, status, value=None):
    expect(page.locator("#memLookupStatus")).to_contain_text(status)
    output = page.locator("#memLookupValue")
    if value is None:
        expect(output).to_be_hidden()
        expect(output).to_have_text("")
    else:
        expect(output).to_be_visible()
        expect(output).to_have_text(value)
        assert output.text_content() == value and output.locator("*").count() == 0


def save(page, text):
    page.get_by_role("textbox", name="要记住的内容").fill(text)
    page.get_by_role("button", name="保存记忆").click()
    expect(page.get_by_role("button", name="查记忆")).to_be_enabled()
    expect(page.locator("#memory li > p").filter(has_text=text)).to_be_visible()


def state_and_owner_flow(browser, workspace, model_url):
    with application(workspace, model_url, 1) as port, opened(browser, port) as (page, sent):
        owner = DesktopClient(port)
        expect(page.locator("#memTagHint")).to_contain_text("记忆[来信称呼]：小张")
        before = owner.request(BASE)
        enter(page, LABEL, by_click=True)
        result(page, "没找到这个完整标签")
        assert owner.request(BASE)["memory"] == before["memory"] == []

        first = tagged(LABEL, VALUE)
        save(page, first)
        result(page, "记忆可能已变更")
        enter(page, LABEL)
        result(page, "查询时保存的内容", VALUE)
        enter(page, "来信")
        result(page, "相似标签或没有标签的记忆不会出现在这里")
        save(page, UNSET + " 这条没有标签")
        enter(page, UNSET)
        result(page, "没找到这个完整标签")

        duplicate = tagged(LABEL, "合成重复称呼")
        save(page, duplicate)
        enter(page, LABEL)
        result(page, "多条记忆使用了同一标签")
        change_memory(page, duplicate, edit=tagged(OTHER, OTHER_VALUE))
        expect(page.locator("#memory li > p").filter(has_text=tagged(OTHER, OTHER_VALUE))).to_be_visible()
        result(page, "记忆可能已变更")
        enter(page, LABEL)
        result(page, "找到一条本机记忆", VALUE)

        save(page, f"记忆[{BROKEN}]少了分隔符")
        enter(page, BROKEN)
        result(page, "标签格式不完整")
        enter(page, "记忆[来信称呼]")
        result(page, "标签未通过检查")
        field = page.get_by_role("textbox", name="完整标签")
        field.fill("   ")
        field.press("Enter")
        expect(field).to_be_focused()
        result(page, "请输入完整标签")
        assert not any(body == {"lookup": ""} for _, _, body in sent)

        change_memory(page, first, edit=tagged(LABEL, EDIT_VALUE))
        expect(page.locator("#memory li > p").filter(has_text=tagged(LABEL, EDIT_VALUE))).to_be_visible()
        enter(page, LABEL)
        result(page, "找到一条本机记忆", EDIT_VALUE)
        page.locator("#memPanel summary").click()
        page.locator("#memPanel summary").click()
        assert page.locator("#memLookupValue").text_content() == ""
        assert all(path in (NOTES, NOTES+"/once") for _, path, _ in sent)
        assert all(set(body) == {"text","request_id","creation_epoch"} for _, path, body in sent if path==NOTES+"/once")
        assert all(set(body) == {"lookup"} for _, _, body in sent if "lookup" in body)
        assert owner.request(BASE)["threads"] == before["threads"] == []
        assert all(not owner.request(BASE)[name] for name in ("actions", "drafts", "reminders", "followups", "alerts"))

    with application(workspace, model_url, 2) as port, opened(browser, port) as (page, sent):
        enter(page, LABEL)
        result(page, "找到一条本机记忆", EDIT_VALUE)
        change_memory(page, tagged(LABEL, EDIT_VALUE))
        expect(page.get_by_role("button", name="查记忆")).to_be_enabled()
        result(page, "记忆可能已变更")
        enter(page, LABEL)
        result(page, "没找到这个完整标签")
        enter(page, OTHER)
        result(page, "找到一条本机记忆", OTHER_VALUE)
        assert len(sent) == 4 and sent[0][2] == {"lookup": LABEL} and sent[-1][2] == {"lookup": OTHER}


def stale_and_failures(browser, workspace, model_url):
    with application(workspace, model_url, 3) as port:
        owner = DesktopClient(port)
        owner.request(NOTES, {"text": tagged(LABEL, VALUE)})
        owner.request(NOTES, {"text": tagged(OTHER, OTHER_VALUE)})
        with opened(browser, port, 390, hold_label=LABEL) as (page, sent):
            page.evaluate("window.deferNoteBody = true")
            enter(page, LABEL)
            page.wait_for_function("() => window.lookupBodies.length === 1", timeout=6000)
            expect(page.get_by_role("button", name="查记忆")).to_be_disabled()
            enter(page, OTHER)
            result(page, "找到一条本机记忆", OTHER_VALUE)
            page.evaluate("async () => { window.lookupBodies.shift()(); await new Promise(resolve => setTimeout(resolve, 0)); }")
            result(page, "找到一条本机记忆", OTHER_VALUE)

            enter(page, LABEL)
            page.wait_for_function("() => window.lookupBodies.length === 1", timeout=6000)
            change_memory(page, tagged(LABEL, VALUE), edit=tagged(LABEL, EDIT_VALUE))
            expect(page.locator("#memory li > p").filter(has_text=tagged(LABEL, EDIT_VALUE))).to_be_visible()
            result(page, "记忆可能已变更")
            page.evaluate("async () => { window.lookupBodies.shift()(); await new Promise(resolve => setTimeout(resolve, 0)); }")
            result(page, "记忆可能已变更")
            page.evaluate("window.deferNoteBody = false")
            enter(page, LABEL)
            result(page, "找到一条本机记忆", EDIT_VALUE)

            page.route("**" + NOTES, lambda route: route.fulfill(
                status=404, content_type="text/html", body="<p>synthetic old service</p>"))
            enter(page, LABEL)
            result(page, "当前本机服务不支持标签查询")
            expect(page.locator("#memory li > p").filter(has_text=tagged(LABEL, EDIT_VALUE))).to_be_visible()
            page.unroute("**" + NOTES)
            page.route("**" + NOTES, lambda route: route.fulfill(status=403, json={"error": "fixture details"}))
            enter(page, LABEL)
            result(page, "当前页面无法访问这项本机记忆")
            assert "fixture details" not in page.locator("#memLookupStatus").text_content()
            page.unroute("**" + NOTES)
            page.route("**" + NOTES, lambda route: route.abort("connectionfailed"))
            enter(page, LABEL)
            result(page, "本次未能查询")
            page.unroute("**" + NOTES)
            enter(page, LABEL)
            result(page, "找到一条本机记忆", EDIT_VALUE)
            assert all(path == NOTES for _, path, _ in sent)

        for width in (320, 390, 1440):
            with opened(browser, port, width) as (page, sent):
                enter(page, LABEL)
                result(page, "找到一条本机记忆", EDIT_VALUE)
                panel = page.locator("#memPanel")
                field, button = page.locator("#memLookupLabel"), page.locator("#memLookupRun")
                boxes = panel.bounding_box(), field.bounding_box(), button.bounding_box()
                main, entry, submit = boxes
                assert main["x"] <= entry["x"] < submit["x"]
                assert submit["x"] + submit["width"] <= main["x"] + main["width"] + 1
                if width < 650:
                    assert submit["height"] >= 44
                assert page.evaluate("document.documentElement.scrollWidth===window.innerWidth")
                assert sent == [("POST", NOTES, {"lookup": LABEL})]


if __name__ == "__main__":
    with TemporaryDirectory(prefix="dot-memory-lookup-web-") as tmp, recording_model() as model, sync_playwright() as pw:
        expect.set_options(timeout=6000)
        browser = pw.chromium.launch(executable_path=os.environ["CHROME"], args=[
            "--no-sandbox", "--no-proxy-server", "--disable-background-networking", "--disable-component-update",
            "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
        ])
        try:
            workspace = Path(tmp)
            state, stale = workspace / "owner-flow", workspace / "stale-responses"
            state.mkdir()
            stale.mkdir()
            state_and_owner_flow(browser, state, model[0])
            stale_and_failures(browser, stale, model[0])
            assert model[-1]() == ()
            print(f"PASS: Chromium {browser.version}; real /assistant, four outcomes, literal values, "
                  "save/edit/delete, cold restart, stale replies, 404/403/offline recovery; 320/390/1440 px; "
                  "zero model requests, unrelated writes, page errors, or browser egress.")
        finally:
            browser.close()
