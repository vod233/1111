"""流程控制页：开始/结束任务。

P1修复：_load() 改为异步（ApiWorker），消除 GUI 线程同步阻塞。
P2修复：_on_action_done 回调中置 None 释放旧 worker 引用。
P3优化：start/stop 提交后轮询任务状态，达到目标状态显示"成功开始/停止"，
       超时则提示"任务仍在处理中，预计还需 X 秒"。
"""
import time
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QHBoxLayout, QLabel, QMessageBox

from .common import (
    BasePage, ApiWorker, app_state,
    make_card_frame, make_primary_btn, make_danger_btn,
    make_metric_card, c,
)


class ProcessPage(BasePage):
    """流程控制页：任务状态展示与控制。"""

    def __init__(self, parent=None):
        super().__init__(
            title="🚀 流程控制",
            subtitle="确保配置保存完毕且已选中AI员工后，可在此开始或结束任务。",
            parent=parent,
        )
        self._action_worker = None   # 动作请求 worker（POST start/stop）
        self._status_worker = None   # 状态查询 worker（GET tasks/status）
        # P3: 任务生效状态轮询（start/stop 提交后异步等待真正生效）
        self._pending_action = None          # "start" | "stop" | None
        self._pending_devices = set()        # 等待生效的设备序列号集合
        self._poll_timer = None              # QTimer 轮询定时器
        self._poll_start_ts = 0.0            # 轮询开始时间戳
        self._poll_timeout = 30              # 轮询超时秒数（start=30, stop=15）
        self._poll_interval = 1.0            # 轮询间隔秒数
        self._build_ui()
        self._load()  # 异步加载，不阻塞

    def _build_ui(self):
        # ====== 卡片1：当前状态 ======
        status_card, status_layout = make_card_frame("当前状态")
        metric_row = QHBoxLayout()
        metric_row.setSpacing(16)
        # 已选设备数
        self.selected_metric = make_metric_card("0", "已选设备数")
        # 任务状态
        self.status_metric = make_metric_card("未知", "任务状态")
        metric_row.addWidget(self.selected_metric, 1)
        metric_row.addWidget(self.status_metric, 1)
        status_layout.addLayout(metric_row)
        self.content_layout.addWidget(status_card)

        # ====== 卡片2：任务控制 ======
        ctrl_card, ctrl_layout = make_card_frame("任务控制")
        btn_row = QHBoxLayout()
        btn_row.setSpacing(12)

        self.start_btn = make_primary_btn("🚀 开始任务")
        self.start_btn.clicked.connect(lambda: self._do_action("/tasks/start"))
        btn_row.addWidget(self.start_btn)

        self.stop_btn = make_danger_btn("● 结束任务")
        self.stop_btn.clicked.connect(self._on_stop_clicked)
        btn_row.addWidget(self.stop_btn)

        ctrl_layout.addLayout(btn_row)
        self.content_layout.addWidget(ctrl_card)

    def _load(self):
        """异步加载任务状态：GET /tasks/status。

        P1修复：原同步 api_get 会阻塞 GUI 线程最长 10 秒，
        改为 ApiWorker 后台请求，回调中更新 UI。
        """
        # 重入保护：上一次状态查询仍在运行时跳过
        if self._status_worker is not None:
            try:
                if self._status_worker.isRunning():
                    return
            except RuntimeError:
                pass
        worker = ApiWorker("GET", "/tasks/status")
        worker.result_ready.connect(self._on_status_loaded)
        worker.start()
        self._status_worker = worker  # 防 GC

    def _on_status_loaded(self, data: dict):
        """状态查询完成回调（GUI 线程执行）。"""
        self._status_worker = None  # 释放引用
        if data.get("success"):
            self._render_status_card(data.get("status", {}) or {})
        else:
            self._update_metric(self.status_metric, "—", "任务状态",
                                color=c("context_color"))

    def _render_status_card(self, status_dict: dict):
        """根据后端返回的 status 字典刷新状态卡片（轮询与加载共用）。"""
        # 已选设备数取自跨页面共享状态 AppState
        selected = app_state().selected_devices
        self._update_metric(self.selected_metric,
                            str(len(selected)), "已选设备数")

        if not status_dict:
            self._update_metric(self.status_metric, "空闲", "任务状态",
                                color=self._status_color("空闲"))
            return

        # status 是 dict {serial: {status: "running", ...}}，遍历统计汇总
        status_counts = {}
        for serial, info in status_dict.items():
            if not isinstance(info, dict):
                continue
            st = str(info.get("status")
                     or info.get("task_status") or "未知")
            status_counts[st] = status_counts.get(st, 0) + 1
        # 汇总显示，如 "running×2 / pause×1"
        summary_text = " / ".join(
            f"{st}×{cnt}" for st, cnt in status_counts.items()
        )
        # 主状态取数量最多的，用于决定配色
        main_status = max(status_counts.items(), key=lambda x: x[1])[0]
        self._update_metric(self.status_metric, summary_text, "任务状态",
                            color=self._status_color(main_status))

    def _update_metric(self, frame, value: str, label: str, color: str = None):
        """更新指标卡内容。"""
        layout = frame.layout()
        if layout is None or layout.count() < 2:
            return
        v_item = layout.itemAt(0)
        l_item = layout.itemAt(1)
        if not v_item or not l_item:
            return
        v_widget = v_item.widget()
        l_widget = l_item.widget()
        if not isinstance(v_widget, QLabel) or not isinstance(l_widget, QLabel):
            return
        v_widget.setText(value)
        if color:
            v_widget.setStyleSheet(f"color: {color}; background: transparent;")
        l_widget.setText(label)

    def _status_color(self, status: str) -> str:
        """根据任务状态返回配色。"""
        s = status.lower()
        if "运行" in status or "run" in s or "进行" in status:
            return c("green")
        if "暂停" in status or "pause" in s:
            return c("yellow")
        if "结束" in status or "stop" in s or "完成" in status:
            return c("red")
        return c("context_color")

    def _do_action(self, path: str):
        """触发任务控制：POST {path} body={devices, platform}

        提交后启动状态轮询，等待任务真正生效后再提示"成功开始/停止"。
        """
        selected = app_state().selected_devices
        if not selected:
            self.set_status("请先在AI员工管理页选择控制设备", "warning")
            return
        # 重入保护：上一个动作请求或轮询仍在运行时忽略
        if self._action_worker is not None:
            try:
                if self._action_worker.isRunning():
                    return
            except RuntimeError:
                pass
        if self._pending_action is not None:
            return  # 已有动作在等待生效
        self._set_buttons_enabled(False)
        action = path.split("/")[-1]
        # 记录待生效动作及目标设备，提交成功后启动轮询
        self._pending_action = action
        self._pending_devices = set(selected)
        self.set_status(f"正在提交 {action} 指令...", "info")
        payload = {"devices": selected, "platform": "douyin"}
        worker = ApiWorker("POST", path, json_body=payload)
        worker.result_ready.connect(self._on_action_done)
        worker.start()
        self._action_worker = worker  # 防 GC

    def _on_action_done(self, data: dict):
        """动作请求完成回调（GUI 线程执行）。

        P1修复：不再调用同步 _load()，改为异步 _load()。
        P2修复：释放旧 worker 引用。
        P3优化：提交成功后启动状态轮询，等待任务真正生效。
        """
        self._action_worker = None  # 释放引用
        if not data.get("success"):
            # 提交失败：清空 pending 状态，恢复按钮
            self._pending_action = None
            self._pending_devices = set()
            self._set_buttons_enabled(True)
            self.set_status(f"失败：{data.get('message', '')}", "danger")
            return

        action = self._pending_action
        if action not in ("start", "stop"):
            # 非启动/停止动作（理论上不会再触发）：直接提示完成
            self._pending_action = None
            self._pending_devices = set()
            self._set_buttons_enabled(True)
            self.set_status(f"操作成功：{data.get('message', '已完成')}", "success")
            self._load()
            return

        # 提交成功，开始轮询任务状态等待真正生效
        self._poll_timeout = 30 if action == "start" else 15
        self._poll_start_ts = time.time()
        verb = "启动" if action == "start" else "停止"
        self.set_status(
            f"指令已提交，任务正在{verb}中...（最多等待 {self._poll_timeout}s）",
            "info",
        )
        # 立即查询一次，后续按定时器轮询
        self._start_polling()

    # ============================================================
    # P3: 任务生效状态轮询
    # ============================================================
    def _start_polling(self):
        """启动状态轮询定时器。"""
        self._stop_polling()  # 先清理旧定时器
        timer = QTimer(self)
        timer.setSingleShot(False)
        timer.timeout.connect(self._poll_task_status)
        timer.start(int(self._poll_interval * 1000))
        self._poll_timer = timer
        # 立即触发一次查询，缩短首检延迟
        self._poll_task_status()

    def _stop_polling(self):
        """停止状态轮询定时器。"""
        if self._poll_timer is not None:
            try:
                self._poll_timer.stop()
                self._poll_timer.deleteLater()
            except RuntimeError:
                pass
            self._poll_timer = None

    def _poll_task_status(self):
        """轮询 /tasks/status，检测目标状态是否达成。"""
        # 状态查询 worker 重入保护
        if self._status_worker is not None:
            try:
                if self._status_worker.isRunning():
                    return
            except RuntimeError:
                pass
        # 超时检查
        elapsed = time.time() - self._poll_start_ts
        if elapsed > self._poll_timeout:
            self._on_poll_timeout()
            return
        worker = ApiWorker("GET", "/tasks/status")
        worker.result_ready.connect(self._on_poll_status)
        worker.start()
        self._status_worker = worker  # 防 GC

    def _on_poll_status(self, data: dict):
        """轮询结果回调：检测目标状态是否达成，同时刷新状态卡片。"""
        self._status_worker = None
        if self._pending_action is None:
            return  # 已被取消
        if not data.get("success"):
            return  # 查询失败：等下一次轮询

        status_dict = data.get("status", {}) or {}
        # 同步刷新状态卡片，让用户实时看到状态变化
        self._render_status_card(status_dict)

        action = self._pending_action
        devices = self._pending_devices

        # 判定目标状态是否达成
        # start 成功：所有目标设备状态为 running
        # stop  成功：所有目标设备状态不为 running（stopped/idle/无记录）
        all_reached = True
        for serial in devices:
            info = status_dict.get(serial)
            if not isinstance(info, dict):
                if action == "start":
                    all_reached = False
                continue
            st = str(info.get("status") or "").lower()
            if action == "start":
                if st != "running":
                    all_reached = False
                    break
            else:  # stop
                if st == "running":
                    all_reached = False
                    break

        if all_reached:
            self._on_poll_success()
        else:
            # 未达成：更新等待提示
            elapsed = int(time.time() - self._poll_start_ts)
            verb = "启动" if action == "start" else "停止"
            remain = max(1, self._poll_timeout - elapsed)
            self.set_status(
                f"任务正在{verb}中...（已等待 {elapsed}s，预计还需 {remain}s）",
                "info",
            )

    def _on_poll_success(self):
        """轮询达成目标状态：提示成功并恢复按钮。"""
        action = self._pending_action
        self._stop_polling()
        self._pending_action = None
        self._pending_devices = set()
        self._set_buttons_enabled(True)
        msg = "✅ 成功开始任务" if action == "start" else "✅ 成功停止任务"
        self.set_status(msg, "success")
        self._load()  # 异步刷新状态卡片

    def _on_poll_timeout(self):
        """轮询超时：任务仍未生效，提示用户稍后查看状态。"""
        action = self._pending_action
        self._stop_polling()
        self._pending_action = None
        self._pending_devices = set()
        self._set_buttons_enabled(True)
        verb = "启动" if action == "start" else "停止"
        self.set_status(
            f"⏳ 任务仍在{verb}中，未在 {self._poll_timeout}s 内生效，"
            f"请稍后查看状态卡片确认",
            "warning",
        )
        self._load()  # 异步刷新状态卡片

    def _on_stop_clicked(self):
        """结束任务：二次确认后 POST /tasks/stop，避免误触中断长时间运行的任务。"""
        # 重入保护：上一个动作请求仍在运行时忽略
        if self._action_worker is not None:
            try:
                if self._action_worker.isRunning():
                    return
            except RuntimeError:
                pass
        reply = QMessageBox.warning(
            self, "确认结束任务",
            "结束任务将立即中断当前正在执行的所有 AI 员工操作。\n\n确定要结束任务吗？",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if reply == QMessageBox.Yes:
            self._do_action("/tasks/stop")

    def _set_buttons_enabled(self, enabled: bool):
        self.start_btn.setEnabled(enabled)
        self.stop_btn.setEnabled(enabled)
