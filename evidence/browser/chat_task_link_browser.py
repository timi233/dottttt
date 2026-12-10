from pathlib import Path
from tempfile import TemporaryDirectory
import os
from playwright.sync_api import sync_playwright, expect
from test_task_alerts import running_service, TaskAlertsTests

def expect_links(fixture, port, thread, task_ids):
    rows=fixture.request(port,f"/api/assistant/threads/{thread}/task-links")["tasks"]
    assert {r["task_id"] for r in rows}==set(task_ids)

with TemporaryDirectory() as tmp, sync_playwright() as pw:
    db=Path(tmp)/"synthetic.sqlite"
    fixture=TaskAlertsTests()
    browser=pw.chromium.launch(executable_path=os.environ["CHROME"],args=["--no-sandbox"])
    try:
        with running_service(db) as port:
            url=f"http://127.0.0.1:{port}"
            a,b=[fixture.request(port,"/api/assistant/threads",{"title":n})["id"] for n in ("合成会话甲","合成会话乙")]
            key=fixture.new_task(port,label="指定合成工作台任务")
            unrelated=fixture.new_task(port,label="无关合成工作台任务")
            for task in (key,unrelated):
                fixture.upload(port,task)
                fixture.outcome(port,task,"complete")

            def browser_flow(width):
                ctx=browser.new_context(viewport={"width":width,"height":844},
                                        has_touch=width<500,is_mobile=width<500)
                try:
                    page=ctx.new_page(); errors=[]; writes=[]
                    page.on("pageerror",lambda e:errors.append(str(e)))
                    page.on("request",lambda r:writes.append(r.url) if r.method=="POST" and r.url.endswith("/task-links") else None)
                    page.goto(url+f"/#task={key}")
                    expect(page.locator("#state")).to_have_text("已完成")
                    expect(page.locator("#attachToChat")).to_have_attribute("href",f"/assistant#attach={key}")
                    tap=lambda locator: locator.tap() if width<500 else locator.click()
                    tap(page.locator("#attachToChat"))
                    expect(page.locator("#taskAttachPreview")).to_have_text("待关联：指定合成工作台任务")
                    expect(page.locator("#taskAttachConfirm")).to_be_enabled()
                    expect(page.locator("#taskAttachThread")).to_contain_text("合成会话乙")
                    assert len(writes)==0
                    expect_links(fixture,port,b,[])
                    # Cancelling does not write or alter any relationship.
                    tap(page.locator("#taskAttachCancel"))
                    expect(page.locator("#taskAttachTray")).to_be_hidden()
                    assert len(writes)==0
                    page.goto(url+f"/#task={key}")
                    tap(page.locator("#attachToChat"))
                    # Must be able to choose a different thread before explicit saving.
                    tap(page.get_by_role("button",name="合成会话甲",exact=True))
                    expect(page.locator("#taskAttachThread")).to_contain_text("合成会话甲")
                    assert len(writes)==0
                    tap(page.locator("#taskAttachConfirm"))
                    expect(page.locator("#taskAttachTray")).to_be_hidden()
                    link=page.locator("#linkedTaskList a")
                    expect(link).to_have_count(1)
                    expect(link).to_have_attribute("href",f"/#task={key}")
                    assert len(writes)==1
                    expect_links(fixture,port,a,[key]);expect_links(fixture,port,b,[])
                    expect(page.locator("#linkedTaskList")).not_to_contain_text(unrelated[:8])
                    page.reload()
                    expect(link).to_have_count(1)
                    expect(page.locator("#taskAttachTray")).to_be_hidden()

                    tap(page.get_by_role("button",name="合成会话乙",exact=True))
                    expect(page.locator("#linkedTaskTray")).to_be_hidden()
                    # Hold a real server response for A after the browser sent the request;
                    # switching to B must discard that earlier payload when it arrives.
                    held=[]
                    def delay(route):
                        if not held: held.append((route,route.fetch()))
                        else: route.continue_()
                    page.route("**/threads/"+a+"/task-links",delay)
                    tap(page.get_by_role("button",name="合成会话甲",exact=True))
                    page.wait_for_timeout(200)
                    assert len(held)==1
                    tap(page.get_by_role("button",name="合成会话乙",exact=True))
                    expect(page.locator("#linkedTaskTray")).to_be_hidden()
                    old,payload=held.pop()
                    old.fulfill(response=payload)
                    page.wait_for_timeout(200)
                    expect(page.locator("#linkedTaskList a")).to_have_count(0)
                    expect(page.locator("#linkedTaskTray")).to_be_hidden()
                    assert not errors,errors
                finally:
                    ctx.close()

            # Mobile covers explicit action; desktop reads that same persisted relation.
            browser_flow(390)
            desktop=browser.new_page(viewport={"width":1440,"height":900})
            desktop.goto(url+"/assistant")
            desktop.get_by_role("button",name="合成会话甲",exact=True).click()
            expect(desktop.locator("#linkedTaskList a")).to_have_attribute("href",f"/#task={key}")
            desktop.locator("#linkedTaskList a").click()
            expect(desktop.locator("#instruction")).to_have_text("指定合成工作台任务")
            desktop.close()
        with running_service(db) as port:
            expect_links(fixture,port,a,[key]);expect_links(fixture,port,b,[])
    finally:
        browser.close()
print("Actual Chromium: touch confirmation/cancel, desktop result, stale thread response ignored, DB restart retained link.")
