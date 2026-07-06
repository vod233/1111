"""个人中心页面：账号信息、设备激活状态、积分余额、授权码验证。

集成在设置页中使用，也可独立打开。
"""
import os
from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QLineEdit,
    QPushButton, QFrame, QSizePolicy, QMessageBox, QApplication,
)

from .common import (
    BasePage, make_card_frame, make_primary_btn, make_secondary_btn,
    make_danger_btn, make_field_label, make_section_label,
    c, font, font_mono, ApiWorker, api_post, api_get,
)


class PersonalCenterPage(BasePage):
    """个人中心面板：展示账号信息、设备状态、积分余额、授权码管理。"""

    def __init__(self, parent=None):
        super().__init__(
            title="个人中心",
            subtitle="管理账号信息、查看积分余额、验证授权码、管理设备绑定",
            parent=parent,
        )
        self._heartbeat_timer = None
        self._build_ui()
        self._load_account_info()

    def _build_ui(self):
        # ============ 账号信息卡片 ============
        card_account, layout_account = make_card_frame("账号信息")

        # 用户名行
        user_row = QHBoxLayout()
        user_icon = QLabel("👤")
        user_icon.setFont(font(18))
        user_icon.setStyleSheet("background: transparent; border: none;")
        self.user_email_label = QLabel("--")
        self.user_email_label.setFont(font(15, bold=True))
        self.user_email_label.setStyleSheet(
            f"color: {c('text_primary')}; background: transparent;"
        )
        user_row.addWidget(user_icon)
        user_row.addWidget(self.user_email_label)
        user_row.addStretch(1)
        layout_account.addLayout(user_row)

        # 设备状态行
        device_row = QHBoxLayout()
        self.device_status_dot = QLabel("●")
        self.device_status_dot.setFont(font(14))
        self.device_status_dot.setStyleSheet(f"color: {c('text_tertiary')}; background: transparent;")
        self.device_status_label = QLabel("设备状态：检测中...")
        self.device_status_label.setFont(font(12))
        self.device_status_label.setStyleSheet(
            f"color: {c('text_secondary')}; background: transparent;"
        )
        device_row.addWidget(self.device_status_dot)
        device_row.addWidget(self.device_status_label)
        device_row.addStretch(1)
        layout_account.addLayout(device_row)

        # 设备指纹（只读，小字）
        fp_row = QHBoxLayout()
        fp_label = QLabel("设备指纹：")
        fp_label.setFont(font(10))
        fp_label.setStyleSheet(f"color: {c('text_tertiary')}; background: transparent;")
        self.fingerprint_label = QLabel("--")
        self.fingerprint_label.setFont(font(10))
        self.fingerprint_label.setStyleSheet(f"color: {c('text_tertiary')}; background: transparent;")
        self.fingerprint_label.setWordWrap(True)
        self.fingerprint_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        fp_row.addWidget(fp_label)
        fp_row.addWidget(self.fingerprint_label, 1)
        layout_account.addLayout(fp_row)

        self.content_layout.addWidget(card_account)

        # ============ 核心资产看板 ============
        card_balance, layout_balance = make_card_frame("积分资产")

        # 余额大数字
        balance_center = QVBoxLayout()
        balance_center.setAlignment(Qt.AlignCenter)

        self.balance_label = QLabel("--")
        self.balance_label.setFont(font_mono(36, bold=True))
        self.balance_label.setAlignment(Qt.AlignCenter)
        self.balance_label.setStyleSheet(
            f"color: {c('context_color')}; background: transparent;"
        )

        self.balance_sub_label = QLabel("≈ -- tokens")
        self.balance_sub_label.setFont(font(12))
        self.balance_sub_label.setAlignment(Qt.AlignCenter)
        self.balance_sub_label.setStyleSheet(
            f"color: {c('text_secondary')}; background: transparent;"
        )

        balance_center.addWidget(self.balance_label)
        balance_center.addWidget(self.balance_sub_label)
        layout_balance.addLayout(balance_center)

        # 按钮行
        btn_row = QHBoxLayout()
        btn_row.setSpacing(12)
        self.refresh_balance_btn = make_primary_btn("🔄 刷新余额")
        self.refresh_balance_btn.clicked.connect(self._on_refresh_balance)
        btn_row.addWidget(self.refresh_balance_btn)

        self.logout_btn = make_danger_btn("🚪 退出登录")
        self.logout_btn.clicked.connect(self._on_logout)
        btn_row.addWidget(self.logout_btn)

        btn_row.addStretch(1)
        layout_balance.addLayout(btn_row)

        self.content_layout.addWidget(card_balance)

        # ============ 授权码验证卡片 ============
        card_license, layout_license = make_card_frame("授权码管理")

        # 输入框 + 验证按钮
        lic_input_row = QHBoxLayout()
        lic_input_row.setSpacing(10)
        self.license_input = QLineEdit()
        self.license_input.setFont(font(13))
        self.license_input.setPlaceholderText("请输入授权码 (如 saa_xxxxxxxx)")
        self.license_input.setStyleSheet(
            f"QLineEdit {{ background-color: {c('bg_base')}; color: {c('text_primary')};"
            f"  border: 1px solid {c('line_soft')}; border-radius: 6px;"
            f"  padding: 10px 12px; font-size: 13px;"
            f"  selection-background-color: {c('context_color')}; }}"
            f"QLineEdit:focus {{ border: 1px solid {c('context_color')}; }}"
        )
        self.license_input.setMinimumHeight(40)
        self.verify_license_btn = make_primary_btn("🔍 验证")
        self.verify_license_btn.clicked.connect(self._on_verify_license)
        lic_input_row.addWidget(self.license_input, 1)
        lic_input_row.addWidget(self.verify_license_btn)
        layout_license.addLayout(lic_input_row)

        # 当前授权码信息
        self.license_info_label = QLabel("当前授权码：未配置")
        self.license_info_label.setFont(font(12))
        self.license_info_label.setStyleSheet(
            f"color: {c('text_secondary')}; background: transparent;"
        )
        self.license_info_label.setWordWrap(True)
        layout_license.addWidget(self.license_info_label)

        self.license_customer_label = QLabel("")
        self.license_customer_label.setFont(font(12))
        self.license_customer_label.setStyleSheet(
            f"color: {c('text_tertiary')}; background: transparent;"
        )
        layout_license.addWidget(self.license_customer_label)

        self.content_layout.addWidget(card_license)

        # 底部留白
        self.content_layout.addStretch(1)

    # ======================== 数据加载 ========================
    def showEvent(self, event):
        """页面显示时加载数据。"""
        super().showEvent(event)
        self._load_account_info()
        self._load_license_info()
        self._start_heartbeat()

    def hideEvent(self, event):
        """页面隐藏时停止心跳。"""
        self._stop_heartbeat()
        super().hideEvent(event)

    def _load_account_info(self):
        """加载账号和设备信息。"""
        # 加载设备指纹
        try:
            from gui.core.device_fingerprint import get_cached_fingerprint, get_cached_device_info
            fp = get_cached_fingerprint()
            self.fingerprint_label.setText(fp[:16] + "..." if len(fp) > 16 else fp)
        except Exception:
            self.fingerprint_label.setText("采集失败")

        # 从 auth.json 读取邮箱
        self._load_auth_email()

        # 查询设备状态
        self._load_device_status()

    def _load_auth_email(self):
        """从本地 auth.json 读取邮箱。"""
        try:
            import json
            config_dir = os.environ.get("APP_CONFIG_DIR") or os.path.join(
                os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                "config",
            )
            auth_path = os.path.join(config_dir, "auth.json")
            if os.path.exists(auth_path):
                with open(auth_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                self.user_email_label.setText(data.get("email", "--"))
            else:
                self.user_email_label.setText("未登录")
        except Exception:
            self.user_email_label.setText("读取失败")

    def _load_device_status(self):
        """查询设备激活状态。"""
        try:
            from gui.core.device_fingerprint import get_cached_fingerprint
            fp = get_cached_fingerprint()
        except Exception:
            fp = ""
        if not fp:
            self._set_device_status("unknown", "无法获取设备指纹")
            return

        if hasattr(self, '_device_worker') and self._device_worker.is_running():
            return
        self._device_worker = ApiWorker("POST", "/auth/device-status", json_body={"device_fingerprint": fp})
        self._device_worker.result_ready.connect(self._on_device_status_loaded)
        self._device_worker.start()

    def _on_device_status_loaded(self, data: dict):
        """处理设备状态响应。"""
        try:
            if not self.isVisible():
                return
        except RuntimeError:
            return
        info = data.get("data", {})
        if info.get("bound"):
            self._set_device_status("active", f"设备状态：已激活 · {info.get('hostname', '')} ({info.get('os_name', '')})")
        else:
            self._set_device_status("inactive", "设备状态：未绑定")

    def _set_device_status(self, status: str, text: str):
        """设置设备状态指示器。"""
        colors = {
            "active": c("green"),
            "inactive": c("yellow"),
            "unknown": c("text_tertiary"),
        }
        self.device_status_dot.setStyleSheet(
            f"color: {colors.get(status, c('text_tertiary'))}; background: transparent;"
        )
        self.device_status_label.setText(text)

    # ======================== 积分余额 ========================
    def _load_license_info(self):
        """从后端获取当前授权码状态和积分余额。"""
        if hasattr(self, '_license_worker') and self._license_worker.is_running():
            return
        self._license_worker = ApiWorker("GET", "/license/status", params={"platform": "douyin"})
        self._license_worker.result_ready.connect(self._on_license_loaded)
        self._license_worker.start()

    def _on_license_loaded(self, data: dict):
        """处理授权信息响应。"""
        try:
            if not self.isVisible():
                return
        except RuntimeError:
            return
        if data.get("success") and data.get("data", {}).get("has_license"):
            info = data["data"]
            balance = info.get("balance_credits", 0)
            token_per = info.get("token_per_credit", 1000)
            self.balance_label.setText(f"{balance:,.0f}")
            self.balance_sub_label.setText(f"≈ {balance * token_per:,} tokens")
            if balance > 0:
                color = c("green")
            elif balance == 0:
                color = c("yellow")
            else:
                color = c("red")
            self.balance_label.setStyleSheet(f"color: {color}; background: transparent;")
            self.license_info_label.setText(f"当前授权码：{info.get('license_key_masked', '--')}")
            self.license_customer_label.setText(f"客户：{info.get('customer_name', '--')}")
        else:
            self.balance_label.setText("--")
            self.balance_sub_label.setText("≈ -- tokens")
            self.balance_label.setStyleSheet(
                f"color: {c('text_tertiary')}; background: transparent;"
            )
            self.license_info_label.setText("当前授权码：未配置")
            self.license_customer_label.setText("")
        self.refresh_balance_btn.setText("🔄 刷新余额")
        self.refresh_balance_btn.setEnabled(True)

    def _on_refresh_balance(self):
        """手动刷新积分余额。"""
        self.refresh_balance_btn.setText("⏳ 刷新中...")
        self.refresh_balance_btn.setEnabled(False)
        self._load_license_info()

    # ======================== 授权码验证 ========================
    def _on_verify_license(self):
        """验证授权码。"""
        key = self.license_input.text().strip()
        if not key:
            self.set_status("请输入授权码", "warning")
            return
        self.verify_license_btn.setText("⏳ 验证中...")
        self.verify_license_btn.setEnabled(False)
        self._verify_worker = ApiWorker("POST", "/license/verify", json_body={"license_key": key})
        self._verify_worker.result_ready.connect(self._on_verify_done)
        self._verify_worker.start()

    def _on_verify_done(self, data: dict):
        """处理授权码验证结果。"""
        self.verify_license_btn.setText("🔍 验证")
        self.verify_license_btn.setEnabled(True)
        if data.get("success"):
            info = data.get("data", {})
            self.set_status(
                f"授权码验证成功！客户：{info.get('customer_name', '--')}，"
                f"余额：{info.get('balance_credits', 0)} 分",
                "success",
            )
            # 自动保存授权码
            self._save_license()
            # 刷新余额
            self._load_license_info()
        else:
            self.set_status(data.get("message", "验证失败"), "danger")

    def _save_license(self):
        """保存授权码到后端。"""
        key = self.license_input.text().strip()
        if not key:
            return
        from .common import api_post
        api_post("/license/save", json_body={"license_key": key, "platform": "douyin"})

    # ======================== 退出登录 ========================
    def _on_logout(self):
        """退出登录：调后端清除 token，清除本地 auth.json，返回登录页。"""
        reply = QMessageBox.question(
            self, "确认退出",
            "确定要退出登录吗？\n退出后需要重新登录才能使用。",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if reply != QMessageBox.Yes:
            return

        self.logout_btn.setText("⏳ 退出中...")
        self.logout_btn.setEnabled(False)

        self._logout_worker = ApiWorker("POST", "/auth/logout")
        self._logout_worker.result_ready.connect(self._on_logout_done)
        self._logout_worker.start()

    def _on_logout_done(self, data: dict):
        """处理退出登录结果。"""
        self.logout_btn.setText("🚪 退出登录")
        self.logout_btn.setEnabled(True)

        # 无论后端返回什么，本地都清除
        self._clear_local_auth()

        # 通知父窗口回到登录页
        QMessageBox.information(self, "已退出", "已退出登录，应用将返回登录页面。")
        # 通过关闭主窗口触发重新登录流程
        parent = self.window()
        if parent:
            parent.close()

    def _clear_local_auth(self):
        """清除本地 auth.json。"""
        try:
            import json
            config_dir = os.environ.get("APP_CONFIG_DIR") or os.path.join(
                os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                "config",
            )
            auth_path = os.path.join(config_dir, "auth.json")
            if os.path.exists(auth_path):
                os.remove(auth_path)
        except Exception:
            pass

    # ======================== 心跳保活 ========================
    def _start_heartbeat(self):
        """启动心跳定时器（每 30 秒）。"""
        if self._heartbeat_timer is not None:
            return
        self._heartbeat_timer = QTimer(self)
        self._heartbeat_timer.timeout.connect(self._do_heartbeat)
        self._heartbeat_timer.start(30000)  # 30 秒

    def _stop_heartbeat(self):
        """停止心跳定时器。"""
        if self._heartbeat_timer is not None:
            self._heartbeat_timer.stop()
            self._heartbeat_timer = None

    def _do_heartbeat(self):
        """发送心跳请求，检测是否被踢下线。"""
        try:
            from gui.core.device_fingerprint import get_cached_fingerprint
            fp = get_cached_fingerprint()
        except Exception:
            return
        if not fp:
            return

        try:
            import json
            config_dir = os.environ.get("APP_CONFIG_DIR") or os.path.join(
                os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                "config",
            )
            auth_path = os.path.join(config_dir, "auth.json")
            token = ""
            if os.path.exists(auth_path):
                with open(auth_path, "r", encoding="utf-8") as f:
                    token = json.load(f).get("token", "")
            if not token:
                return
        except Exception:
            return

        if hasattr(self, '_heartbeat_worker') and self._heartbeat_worker.is_running():
            return
        self._heartbeat_worker = ApiWorker("POST", "/auth/heartbeat", json_body={
            "token": token,
            "device_fingerprint": fp,
        }, timeout=10)
        self._heartbeat_worker.result_ready.connect(self._on_heartbeat_done)
        self._heartbeat_worker.start()

    def _on_heartbeat_done(self, data: dict):
        """处理心跳响应。"""
        try:
            if not self.isVisible():
                return
        except RuntimeError:
            return
        if data.get("kicked"):
            self._stop_heartbeat()
            QMessageBox.warning(
                self, "已被强制下线",
                data.get("message", "账号在其他设备登录，当前设备已被强制下线。"),
            )
            self._clear_local_auth()
            parent = self.window()
            if parent:
                parent.close()
        elif not data.get("valid"):
            # Token 失效，可能已过期
            pass  # 静默处理，下次 check 时会触发重新登录