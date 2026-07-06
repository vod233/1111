"""系统设置页：个人中心、字体大小、界面外观、窗口行为等通用配置。"""
import os
import json
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QHBoxLayout, QVBoxLayout, QLabel, QSlider, QComboBox,
    QSpinBox, QCheckBox, QButtonGroup, QRadioButton,
    QLineEdit, QPushButton, QMessageBox,
)

from .common import (
    BasePage, make_card_frame, make_primary_btn, make_secondary_btn,
    make_danger_btn, make_field_label, make_section_label, make_spinbox,
    make_checkbox, c, font, font_mono, ApiWorker,
)


class SettingsPage(BasePage):
    """系统设置页（含个人中心）。"""

    def __init__(self, parent=None):
        super().__init__(
            title="系统设置",
            subtitle="自定义界面外观、字体大小、窗口行为等通用配置。修改后点击保存立即生效。",
            parent=parent,
        )
        self._settings = None
        self._heartbeat_timer = None
        self._build_ui()
        self._load_settings()
        self._load_personal_center()

    def _build_ui(self):
        # ============ 个人中心卡片 ============
        card_pc, layout_pc = make_card_frame("个人中心")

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
        layout_pc.addLayout(user_row)

        # 设备状态行
        device_row = QHBoxLayout()
        self.device_status_dot = QLabel("●")
        self.device_status_dot.setFont(font(14))
        self.device_status_dot.setStyleSheet(
            f"color: {c('text_tertiary')}; background: transparent;"
        )
        self.device_status_label = QLabel("设备状态：检测中...")
        self.device_status_label.setFont(font(12))
        self.device_status_label.setStyleSheet(
            f"color: {c('text_secondary')}; background: transparent;"
        )
        device_row.addWidget(self.device_status_dot)
        device_row.addWidget(self.device_status_label)
        device_row.addStretch(1)
        layout_pc.addLayout(device_row)

        # 设备指纹（只读，小字）
        fp_row = QHBoxLayout()
        fp_label = QLabel("设备指纹：")
        fp_label.setFont(font(10))
        fp_label.setStyleSheet(f"color: {c('text_tertiary')}; background: transparent;")
        self.fingerprint_label = QLabel("--")
        self.fingerprint_label.setFont(font(10))
        self.fingerprint_label.setStyleSheet(
            f"color: {c('text_tertiary')}; background: transparent;"
        )
        self.fingerprint_label.setWordWrap(True)
        self.fingerprint_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        fp_row.addWidget(fp_label)
        fp_row.addWidget(self.fingerprint_label, 1)
        layout_pc.addLayout(fp_row)

        # 积分余额（大数字）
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
        self.balance_type_label = QLabel("积分类型：--")
        self.balance_type_label.setFont(font(11))
        self.balance_type_label.setAlignment(Qt.AlignCenter)
        self.balance_type_label.setStyleSheet(
            f"color: {c('text_tertiary')}; background: transparent;"
        )
        balance_center.addWidget(self.balance_label)
        balance_center.addWidget(self.balance_sub_label)
        balance_center.addWidget(self.balance_type_label)
        layout_pc.addLayout(balance_center)

        # 按钮行：刷新余额 + 退出登录
        btn_row = QHBoxLayout()
        btn_row.setSpacing(12)
        self.refresh_balance_btn = make_primary_btn("🔄 刷新余额")
        self.refresh_balance_btn.clicked.connect(self._on_refresh_balance)
        btn_row.addWidget(self.refresh_balance_btn)

        self.logout_btn = make_danger_btn("🚪 退出登录")
        self.logout_btn.clicked.connect(self._on_logout)
        btn_row.addWidget(self.logout_btn)

        btn_row.addStretch(1)
        layout_pc.addLayout(btn_row)

        self.content_layout.addWidget(card_pc)

        # ============ 授权码验证卡片 ============
        card_license, layout_license = make_card_frame("授权码管理")

        lic_input_row = QHBoxLayout()
        lic_input_row.setSpacing(10)
        self.license_input = QLineEdit()
        self.license_input.setFont(font(13))
        self.license_input.setPlaceholderText("请输入授权码 (如 saa_xxxxxxxx)")
        self.license_input.setStyleSheet(
            f"QLineEdit {{ background-color: {c('dark_one')}; color: {c('text_title')};"
            f"  border: 1px solid {c('dark_four')}; border-radius: 6px;"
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

        self.license_device_label = QLabel("")
        self.license_device_label.setFont(font(12))
        self.license_device_label.setStyleSheet(
            f"color: {c('text_tertiary')}; background: transparent;"
        )
        self.license_device_label.setWordWrap(True)
        layout_license.addWidget(self.license_device_label)

        self.content_layout.addWidget(card_license)

        # ============ 外观设置 ============
        card_appearance, layout_appearance = make_card_frame("外观设置")

        # 字体大小
        layout_appearance.addWidget(make_field_label("字体大小："))
        font_row = QHBoxLayout()
        self.font_size_slider = QSlider(Qt.Horizontal)
        self.font_size_slider.setMinimum(6)
        self.font_size_slider.setMaximum(16)
        self.font_size_slider.setValue(9)
        self.font_size_slider.setStyleSheet(
            f"QSlider::groove:horizontal {{ background-color: {c('dark_three')};"
            f"  height: 6px; border-radius: 3px; }}"
            f"QSlider::handle:horizontal {{ background-color: {c('context_color')};"
            f"  width: 18px; height: 18px; margin: -7px 0; border-radius: 9px; }}"
            f"QSlider::handle:horizontal:hover {{ background-color: {c('context_hover')}; }}"
            f"QSlider::sub-page:horizontal {{ background-color: {c('context_color')};"
            f"  border-radius: 3px; }}"
        )
        self.font_size_value = QLabel("9 pt")
        self.font_size_value.setFont(font(13, bold=True))
        self.font_size_value.setStyleSheet(
            f"color: {c('text_title')}; background: transparent; min-width: 50px;"
        )
        self.font_size_value.setAlignment(Qt.AlignCenter)
        self.font_size_slider.valueChanged.connect(
            lambda v: self.font_size_value.setText(f"{v} pt")
        )
        font_row.addWidget(self.font_size_slider, 1)
        font_row.addWidget(self.font_size_value)
        layout_appearance.addLayout(font_row)

        # 字体族
        layout_appearance.addWidget(make_field_label("字体族："))
        self.font_family_combo = QComboBox()
        self.font_family_combo.setFont(font(13))
        self.font_family_combo.setStyleSheet(
            f"QComboBox {{ background-color: {c('dark_one')}; color: {c('text_title')};"
            f"  border: 1px solid {c('dark_four')}; border-radius: 6px;"
            f"  padding: 8px 10px; font-size: 13px;"
            f"  selection-background-color: {c('context_color')}; }}"
            f"QComboBox:focus {{ border: 1px solid {c('context_color')}; }}"
            f"QComboBox::drop-down {{ border: none; width: 24px; }}"
            f"QComboBox QAbstractItemView {{ background-color: {c('dark_two')};"
            f"  color: {c('text_title')}; selection-background-color: {c('context_color')};"
            f"  border: 1px solid {c('dark_four')}; }}"
        )
        self.font_family_combo.setMinimumHeight(36)
        self._populate_font_families()
        layout_appearance.addWidget(self.font_family_combo)

        self.content_layout.addWidget(card_appearance)

        # ============ 窗口设置 ============
        card_window, layout_window = make_card_frame("窗口设置")

        # 启动窗口大小
        layout_window.addWidget(make_field_label("启动窗口大小："))
        size_row = QHBoxLayout()
        size_left = QVBoxLayout()
        size_right = QVBoxLayout()

        size_left.addWidget(make_field_label("宽度："))
        self.window_width_spin = make_spinbox(min_val=800, max_val=3840, default=1400, suffix="px")
        size_left.addWidget(self.window_width_spin)

        size_right.addWidget(make_field_label("高度："))
        self.window_height_spin = make_spinbox(min_val=500, max_val=2160, default=720, suffix="px")
        size_right.addWidget(self.window_height_spin)

        size_row.addLayout(size_left)
        size_row.addLayout(size_right)
        layout_window.addLayout(size_row)

        # 动画时长
        layout_window.addWidget(make_field_label("界面动画时长："))
        anim_row = QHBoxLayout()
        self.anim_speed_slider = QSlider(Qt.Horizontal)
        self.anim_speed_slider.setMinimum(100)
        self.anim_speed_slider.setMaximum(1000)
        self.anim_speed_slider.setSingleStep(50)
        self.anim_speed_slider.setValue(500)
        self.anim_speed_slider.setStyleSheet(
            f"QSlider::groove:horizontal {{ background-color: {c('dark_three')};"
            f"  height: 6px; border-radius: 3px; }}"
            f"QSlider::handle:horizontal {{ background-color: {c('context_color')};"
            f"  width: 18px; height: 18px; margin: -7px 0; border-radius: 9px; }}"
            f"QSlider::handle:horizontal:hover {{ background-color: {c('context_hover')}; }}"
            f"QSlider::sub-page:horizontal {{ background-color: {c('context_color')};"
            f"  border-radius: 3px; }}"
        )
        self.anim_speed_value = QLabel("500 ms")
        self.anim_speed_value.setFont(font(13, bold=True))
        self.anim_speed_value.setStyleSheet(
            f"color: {c('text_title')}; background: transparent; min-width: 60px;"
        )
        self.anim_speed_value.setAlignment(Qt.AlignCenter)
        self.anim_speed_slider.valueChanged.connect(
            lambda v: self.anim_speed_value.setText(f"{v} ms")
        )
        anim_row.addWidget(self.anim_speed_slider, 1)
        anim_row.addWidget(self.anim_speed_value)
        layout_window.addLayout(anim_row)

        # 自定义标题栏
        self.custom_titlebar_cb = make_checkbox("启用自定义标题栏（深色无边框窗口）", True)
        layout_window.addWidget(self.custom_titlebar_cb)

        self.content_layout.addWidget(card_window)

        # ============ 侧边栏设置 ============
        card_sidebar, layout_sidebar = make_card_frame("侧边栏设置")

        # 左侧菜单宽度
        layout_sidebar.addWidget(make_field_label("左侧菜单展开宽度："))
        self.left_menu_width_spin = make_spinbox(min_val=150, max_val=400, default=240, suffix="px")
        layout_sidebar.addWidget(self.left_menu_width_spin)

        # 左右栏宽度
        col_row = QHBoxLayout()
        col_left = QVBoxLayout()
        col_right = QVBoxLayout()

        col_left.addWidget(make_field_label("左栏宽度："))
        self.left_col_width_spin = make_spinbox(min_val=150, max_val=400, default=240, suffix="px")
        col_left.addWidget(self.left_col_width_spin)

        col_right.addWidget(make_field_label("右栏宽度："))
        self.right_col_width_spin = make_spinbox(min_val=150, max_val=400, default=240, suffix="px")
        col_right.addWidget(self.right_col_width_spin)

        col_row.addLayout(col_left)
        col_row.addLayout(col_right)
        layout_sidebar.addLayout(col_row)

        self.content_layout.addWidget(card_sidebar)

        # ============ 保存按钮 ============
        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        self.reset_btn = make_secondary_btn("恢复默认")
        self.reset_btn.clicked.connect(self._on_reset)
        btn_row.addWidget(self.reset_btn)
        self.save_btn = make_primary_btn("💾 保存设置")
        self.save_btn.clicked.connect(self._on_save)
        btn_row.addWidget(self.save_btn)
        btn_row.addStretch(1)
        self.content_layout.addLayout(btn_row)

    def _populate_font_families(self):
        """填充可用中文字体列表（优先常见免费商用/系统字体）。"""
        from PySide6.QtGui import QFontDatabase
        try:
            # PySide6 6.4+ 推荐使用静态方法，避免实例化 QFontDatabase
            all_families = QFontDatabase.families()
        except Exception:
            all_families = []

        preferred = [
            "Microsoft YaHei UI", "Microsoft YaHei",
            "SimHei", "SimSun", "KaiTi", "FangSong",
            "Noto Sans CJK SC", "Noto Sans SC",
            "Source Han Sans CN", "PingFang SC",
            "Segoe UI", "Arial",
        ]
        available_preferred = [f for f in preferred if f in all_families]
        self.font_family_combo.addItems(available_preferred)
        if not available_preferred and all_families:
            self.font_family_combo.addItems(all_families[:20])

    def _load_settings(self):
        """从 settings.json 加载当前配置。"""
        try:
            from gui.core.json_settings import Settings
            s = Settings()
            self._settings = s.items

            # 字体设置
            font_cfg = self._settings.get("font", {})
            family = font_cfg.get("family", "Microsoft YaHei UI")
            text_size = font_cfg.get("text_size", 9)

            idx = self.font_family_combo.findText(family)
            if idx >= 0:
                self.font_family_combo.setCurrentIndex(idx)

            self.font_size_slider.setValue(max(6, min(16, text_size)))
            self.font_size_value.setText(f"{text_size} pt")

            # 窗口大小
            startup = self._settings.get("startup_size", [1400, 720])
            self.window_width_spin.setValue(startup[0] if len(startup) > 0 else 1400)
            self.window_height_spin.setValue(startup[1] if len(startup) > 1 else 720)

            # 动画时长
            self.anim_speed_slider.setValue(self._settings.get("time_animation", 500))
            self.anim_speed_value.setText(f"{self._settings.get('time_animation', 500)} ms")

            # 自定义标题栏
            self.custom_titlebar_cb.setChecked(
                self._settings.get("custom_title_bar", True)
            )

            # 左侧菜单宽度
            left_menu = self._settings.get("lef_menu_size", {"maximum": 240})
            self.left_menu_width_spin.setValue(left_menu.get("maximum", 240))

            # 左右栏宽度
            left_col = self._settings.get("left_column_size", {"maximum": 240})
            right_col = self._settings.get("right_column_size", {"maximum": 240})
            self.left_col_width_spin.setValue(left_col.get("maximum", 240))
            self.right_col_width_spin.setValue(right_col.get("maximum", 240))

        except Exception as e:
            self.set_status(f"加载设置失败：{e}", "danger")

    def _on_save(self):
        """保存设置到 settings.json 并立即应用字体大小。"""
        try:
            from gui.core.json_settings import Settings
            s = Settings()

            # 字体大小
            pt_size = self.font_size_slider.value()
            s.items["font"]["family"] = self.font_family_combo.currentText()
            s.items["font"]["text_size"] = pt_size
            s.items["font"]["title_size"] = pt_size + 1

            # 窗口大小
            s.items["startup_size"] = [
                self.window_width_spin.value(),
                self.window_height_spin.value(),
            ]

            # 动画时长
            s.items["time_animation"] = self.anim_speed_slider.value()

            # 自定义标题栏
            s.items["custom_title_bar"] = self.custom_titlebar_cb.isChecked()

            # 左侧菜单宽度
            s.items["lef_menu_size"]["maximum"] = self.left_menu_width_spin.value()

            # 左右栏宽度
            s.items["left_column_size"]["maximum"] = self.left_col_width_spin.value()
            s.items["right_column_size"]["maximum"] = self.right_col_width_spin.value()

            s.serialize()

            # 立即应用字体大小
            self._apply_font_size(pt_size, self.font_family_combo.currentText())

            self.set_status("设置已保存，字体已立即生效。窗口/动画设置重启后生效。", "success")

        except Exception as e:
            self.set_status(f"保存失败：{e}", "danger")

    def _apply_font_size(self, pt_size: int, family: str):
        """立即应用全局字体大小（pt）。"""
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance()
        if app:
            f = app.font()
            f.setFamily(family)
            f.setPointSize(pt_size)
            app.setFont(f)

    def _on_reset(self):
        """恢复默认设置。"""
        self.font_family_combo.setCurrentText("Microsoft YaHei UI")
        self.font_size_slider.setValue(9)
        self.font_size_value.setText("9 pt")
        self.window_width_spin.setValue(1400)
        self.window_height_spin.setValue(720)
        self.anim_speed_slider.setValue(500)
        self.anim_speed_value.setText("500 ms")
        self.custom_titlebar_cb.setChecked(True)
        self.left_menu_width_spin.setValue(240)
        self.left_col_width_spin.setValue(240)
        self.right_col_width_spin.setValue(240)
        self.set_status("已恢复默认值，点击保存以生效。", "info")

    def showEvent(self, event):
        """页面显示时加载个人中心数据并启动心跳。"""
        super().showEvent(event)
        self._load_personal_center()
        self._load_license_info()
        self._start_heartbeat()

    def hideEvent(self, event):
        """页面隐藏时停止心跳。"""
        self._stop_heartbeat()
        super().hideEvent(event)

    # ======================== 个人中心 ========================
    def _load_personal_center(self):
        """加载个人中心数据：用户名、设备指纹、设备状态。"""
        # 加载设备指纹
        try:
            from gui.core.device_fingerprint import get_cached_fingerprint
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
            self._set_device_status("unknown", "设备状态：无法获取设备指纹")
            return

        if hasattr(self, '_device_worker') and self._device_worker.is_running():
            return
        self._device_worker = ApiWorker("POST", "/auth/device-status", json_body={"device_fingerprint": fp})
        self._device_worker.result_ready.connect(self._on_device_status_loaded)
        self._device_worker.start()

    def _on_device_status_loaded(self, data: dict):
        try:
            if not self.isVisible():
                return
        except RuntimeError:
            return
        info = data.get("data", {})
        if info.get("bound"):
            self._set_device_status(
                "active",
                f"设备状态：已激活 · {info.get('hostname', '')} ({info.get('os_name', '')})",
            )
        else:
            self._set_device_status("inactive", "设备状态：未绑定")

    def _set_device_status(self, status: str, text: str):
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
            # 积分类型：账号积分 vs 设备积分（旧机制）
            if info.get("account_mode"):
                self.balance_type_label.setText("积分类型：账号积分（跨设备通用）")
                self.balance_type_label.setStyleSheet(f"color: {c('context_color')}; background: transparent;")
            else:
                self.balance_type_label.setText("积分类型：设备积分（仅本机）")
                self.balance_type_label.setStyleSheet(f"color: {c('text_tertiary')}; background: transparent;")
            # 设备绑定状态
            acct = info.get("account_id", "")
            if acct:
                self.license_device_label.setText(f"绑定账号：{acct}  |  设备限制：1台/授权码")
            else:
                self.license_device_label.setText("设备限制：1台/授权码（未绑定账号）")
        else:
            self.balance_label.setText("--")
            self.balance_sub_label.setText("≈ -- tokens")
            self.balance_label.setStyleSheet(
                f"color: {c('text_tertiary')}; background: transparent;"
            )
            self.license_info_label.setText("当前授权码：未配置")
            self.license_customer_label.setText("")
            self.balance_type_label.setText("积分类型：--")
            self.balance_type_label.setStyleSheet(f"color: {c('text_tertiary')}; background: transparent;")
            self.license_device_label.setText("")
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
        self.verify_license_btn.setText("🔍 验证")
        self.verify_license_btn.setEnabled(True)
        if data.get("success"):
            info = data.get("data", {})
            self.set_status(
                f"授权码验证成功！客户：{info.get('customer_name', '--')}，"
                f"余额：{info.get('balance_credits', 0)} 分",
                "success",
            )
            # 保存授权码
            from .common import api_post
            api_post("/license/save", json_body={"license_key": self.license_input.text().strip(), "platform": "douyin"})
            # 刷新余额
            self._load_license_info()
        else:
            self.set_status(data.get("message", "验证失败"), "danger")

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
        self.logout_btn.setText("🚪 退出登录")
        self.logout_btn.setEnabled(True)
        self._clear_local_auth()
        QMessageBox.information(self, "已退出", "已退出登录，应用将返回登录页面。")
        parent = self.window()
        if parent:
            parent.close()

    def _clear_local_auth(self):
        """清除本地 auth.json。"""
        try:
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
        if self._heartbeat_timer is not None:
            return
        self._heartbeat_timer = QTimer(self)
        self._heartbeat_timer.timeout.connect(self._do_heartbeat)
        self._heartbeat_timer.start(30000)

    def _stop_heartbeat(self):
        if self._heartbeat_timer is not None:
            self._heartbeat_timer.stop()
            self._heartbeat_timer = None

    def _do_heartbeat(self):
        try:
            from gui.core.device_fingerprint import get_cached_fingerprint
            fp = get_cached_fingerprint()
        except Exception:
            return
        if not fp:
            return

        try:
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
