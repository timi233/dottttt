"""Common browser-only probe: never starts a server or writes to its database directly."""
from hashlib import sha256

from playwright.sync_api import expect

from evidence.office.docx_fixture import QUERY, document
from evidence.browser.word_upload_observation import WordUploadObservation
from evidence.browser.word_preview_observation import observe_preview


def exercise_same_name_identity(page, port):
    """The caller owns the disposable service. Only one preview reply is substituted."""
    origin = f"http://127.0.0.1:{port}"
    same_name = "交接.docx"
    docs = [
        document("编号：北", "负责人：北组"),
        document("编号：南", "", "负责人：南组"),
        document("编号：复核", "", "负责人：南组"),
    ]
    inputs = [dict(name=same_name, buffer=blob,
                   mimeType="application/vnd.openxmlformats-officedocument.wordprocessingml.document")
              for blob in docs]
    page.goto(origin + "/")
    page.locator("#new").click()
    page.locator("#prompt").fill(QUERY)
    page.locator("#count").fill("3")
    with page.expect_response(lambda r: r.url == origin + "/api/tasks"
                              and r.request.method == "POST") as created:
        page.locator("#create").click()
    assert created.value.status == 201
    batch = created.value.json()["batch_id"]
    expect(page.locator("#counts")).to_have_text("已就绪 0 / 3")
    expect(page.locator("#picker")).to_be_enabled()
    page.locator("#picker").set_input_files(inputs)
    # Keep the existing 5s gate and all original identity assertions. If
    # it fails, distinguish no request, pending HTTP, returned receipts and
    # a stale UI without a second read/write or any filenames in the log.
    with WordUploadObservation(page, origin, batch).watch() as observation:
        page.locator("#upload").click()
        try:
            expect(page.locator("#state")).to_have_text("已完成")
        except AssertionError:
            print("Word upload gate evidence: " + observation.report(), flush=True)
            raise
    expect(page.locator("#hint")).to_have_text("原文字段核对 · 未调用模型")
    citations = page.locator("#wordCitationLinks")
    first = citations.get_by_role("button", name="查看附件 1 · 正文第 2 段", exact=True)
    second = citations.get_by_role("button", name="查看附件 2 · 正文第 3 段", exact=True)
    expect(first).to_be_visible()
    expect(second).to_be_visible()
    path = f"/api/tasks/{batch}/sources/1"

    # Two originals have exactly the same filename, cited quote
    # and paragraph. Substitute a genuine response for the other
    # slot; the surrounding text must not be presented as verified.
    third = citations.get_by_role("button", name="查看附件 3 · 正文第 3 段", exact=True)
    third_url = origin + f"/api/tasks/{batch}/sources/2"
    with observe_preview(page, origin + path) as press_returned:
        with page.expect_response(lambda r: r.url == origin + path and r.request.method == "POST") as genuine:
            second.press("Enter")
            press_returned()
    assert genuine.value.status == 200
    other = genuine.value.json()
    assert other["word_locator"] == {"task_id": batch, "attachment": 2,
                                    "sha256": sha256(docs[1]).hexdigest(), "paragraph_count": 3}
    expect(page.locator("#sourceBody mark")).to_have_text("正文第 3 段：负责人：南组")
    page.locator("#sourceClose").press("Enter")
    page.route(third_url, lambda route: route.fulfill(json=other), times=1)
    third.press("Enter")
    expect(page.locator("#sourceStatus")).to_have_text("无法核对当前 Word 原件的段号信息，未显示原文。")
    expect(page.locator("#sourceBody")).to_be_hidden()
    expect(page.locator("#sourceBody")).to_have_text("")
    expect(page.locator("#sourceBody mark")).to_have_count(0)
    page.locator("#sourceClose").press("Enter")
    with page.expect_response(lambda r: r.url == third_url and r.request.method == "POST") as genuine_third:
        third.press("Enter")
    assert genuine_third.value.status == 200
    assert genuine_third.value.json()["word_locator"] == {"task_id": batch, "attachment": 3,
                                                         "sha256": sha256(docs[2]).hexdigest(), "paragraph_count": 3}
    expect(page.locator("#sourceBody mark")).to_have_text("正文第 3 段：负责人：南组")
    expect(page.locator("#sourceBody")).to_contain_text("编号：复核")
    expect(page.locator("#sourceBody")).not_to_contain_text("编号：南")
    page.locator("#sourceClose").press("Enter")
    return batch
