"""Desktop + Chromium: natural single-field recall after edit, delete and restart.

CHROME=/path/to/chromium PYTHONPATH=. python -B evidence/browser/test_preference_recall_browser.py
"""
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.sync_api import expect, sync_playwright

from test_memory_snapshot_browser import (
    BASE, DesktopClient, NOTES, answer_on_desktop, application, change_memory,
    memory_page, memory_rows, no_actions, recording_model,
)


TITLE = "口味核对"
BEFORE = "点心偏好 / Snack preference: Papaya"
AFTER = "点心偏好 / Snack preference: Melon"
OTHER = "午饭偏好 / Lunch preference: Mint"


def send(page, q, expected):
    page.get_by_role("button", name=TITLE, exact=True).click()
    expect(page.locator("#chatTitle")).to_have_text(TITLE)
    page.locator("#prompt").fill(q)
    page.locator("#send").click()
    expect(page.locator("#prompt")).to_have_value("")
    expect(page.locator("#messages .bubble:not(.human) p").last).to_have_text(expected)
    assert page.evaluate("document.documentElement.scrollWidth===window.innerWidth")


def verify(browser, work, url, capture):
    with application(work, url, 1) as port:
        desktop = DesktopClient(port)
        thread_id = desktop.request(BASE + "/threads", {"title": TITLE})["id"]
        desktop.request(NOTES, {"text": OTHER})
        with memory_page(browser, port) as (page, _):
            page.locator("#memText").fill(BEFORE)
            page.get_by_role("button", name="保存记忆", exact=True).click()
            memory_rows(page, [BEFORE, OTHER])
            send(page, "还记得我的点心偏好吗？", "已保存的点心偏好：Papaya")
            change_memory(page, BEFORE, edit=AFTER)
            memory_rows(page, [AFTER, OTHER])
    with application(work, url, 2) as port, memory_page(browser, port) as (page, _):
        page.set_viewport_size({"width": 390, "height": 844})
        memory_rows(page, [AFTER, OTHER])
        send(page, "What's my snack preference?", "Saved snack preference: Melon")
        change_memory(page, AFTER)
        memory_rows(page, [OTHER])
    with application(work, url, 3) as port, memory_page(browser, port) as (page, _):
        page.set_viewport_size({"width": 320, "height": 640})
        memory_rows(page, [OTHER])
        send(page, "我的点心偏好是什么来着？", "没找到可核对的“点心偏好”记录。")
        desktop = DesktopClient(port)
        history = answer_on_desktop(desktop, thread_id, "Do you remember my snack preference?")["messages"]
        assert len(history) == 8 and history[-1]["text"] == "I couldn't verify a saved entry for snack preference."
        assert "Papaya" in history[1]["text"] and "Melon" in history[3]["text"]
        no_actions(desktop)
        assert capture() == (), "explicit saved recall must not send inference requests"


if __name__ == "__main__":
    with TemporaryDirectory() as data, sync_playwright() as pw, recording_model() as (url, _, _, capture):
        browser = pw.chromium.launch(executable_path=os.environ["CHROME"], args=[
            "--no-sandbox", "--no-proxy-server", "--disable-background-networking", "--disable-component-update",
            "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
        ])
        try:
            verify(browser, Path(data), url, capture)
            print(f"PASS Chromium {browser.version}: 1440/390/320, 3 server lifetimes, "
                  "one thread, current saved recall, no inference, no other action.")
        finally:
            browser.close()
