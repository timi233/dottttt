"""Native selection bridge for an explicitly injected outbound runtime."""
from mobile_outbound_runtime import DesktopOutboundRuntime


class OutboundDesktopControls:
    def __init__(self, view, runtime):
        if type(runtime) is not DesktopOutboundRuntime or not runtime.owns_local_view(view.api.port):
            raise ValueError("需要与本机桌面同一工作区的出站续聊服务。")
        self.view, self.runtime = view, runtime
        self.dialog = None
        self.generation = 0
        view.mobile_button.configure(text="手机续聊（受控）", command=self.open)

    def selection_changed(self):
        self.generation += 1
        self.close()

    def close(self):
        dialog, self.dialog = self.dialog, None
        if dialog is not None:
            dialog.close()

    def open(self):
        app, runtime = self.view, self.runtime
        chosen, stamp = app.chat_id, self.generation
        if not chosen or not any(row.get("id") == chosen for row in app.thread_rows):
            app.status.set("请先选择一条已有会话。")
            return
        if self.dialog is not None and self.dialog.window.winfo_exists():
            self.dialog.window.lift()
            return

        from mobile_outbound_owner_dialog import open_native_outbound_review

        def current(review):
            return (self.runtime is runtime and app._outbound_ui is self and runtime.owns_local_view(app.api.port)
                    and self.generation == stamp and app.chat_id == chosen == review.thread_id
                    and any(row.get("id") == chosen for row in app.thread_rows))

        self.dialog = open_native_outbound_review(enabled=True, parent=app.root, runtime=runtime,
                                                   thread_id=chosen, scope_current=current)
        if self.dialog is None:
            app.status.set("没有可审批的手机续聊请求，未开始连接或发送。")
