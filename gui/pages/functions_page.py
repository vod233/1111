"""AI员工功能自主选择页：勾选 AI 员工执行任务时启用的功能。"""
from PySide6.QtWidgets import QHBoxLayout

from .common import (
    BasePage, api_get, ApiWorker,
    make_card_frame, make_primary_btn, make_checkbox, make_radio_group,
    make_text_edit, make_field_label, c,
)


class FunctionsPage(BasePage):
    """AI员工功能自主选择页。"""

    def __init__(self, parent=None):
        super().__init__(
            title="AI员工功能自主选择",
            subtitle="AI员工执行任务时，将严格按照下方从上到下的顺序执行已勾选功能。",
            parent=parent,
        )
        self._config = {}
        self._checkboxes = {}
        self._worker = None  # 防 GC
        self._build_ui()
        self._load_config()

    def _build_ui(self):
        # 功能开关卡片
        card, card_layout = make_card_frame("功能开关")
        # 各功能定义：(配置字段, 显示文案, 默认值, help 文本)
        items = [
            ("enable_like", "点赞", True, ""),
            ("night_mode_enabled", "🌙 夜间静默策略", True,
             "23:00-07:00 等待到早晨"),
            ("enable_anti_detection_probability", "🎲 概率决策策略（防风控）",
             False, "按概率随机执行"),
            ("turbo_test_mode", "⚡ 极速测试模式（临时调试）", False,
             "跳过人性化等待"),
        ]
        for field, label, default, help_text in items:
            cb = make_checkbox(label, checked=default)
            if help_text:
                # help 文本挂到 tooltip，避免破坏纵向排列
                cb.setToolTip(help_text)
            self._checkboxes[field] = cb
            card_layout.addWidget(cb)
        self.content_layout.addWidget(card)

        # 业务模式选择
        mode_card, mode_layout = make_card_frame("业务模式")
        self._mode_group_box, self._mode_btn_group, self._mode_radios = make_radio_group(
            [
                {"value": 1, "label": "模式1：作者私信流（关注 + 私信作者）"},
                {"value": 2, "label": "模式2：评论区截流（发评论 + 识别回复 + 楼中楼私信）"},
                {"value": 3, "label": "模式3：自定义评论截流（自定义主评论 + 意向识别 + 自定义楼中楼回复）"},
            ],
            default=2,
        )
        mode_layout.addWidget(self._mode_group_box)
        self.content_layout.addWidget(mode_card)

        # 模式3专属配置卡片（默认隐藏，选中模式3时显示）
        self._mode3_cards = []

        # 3.1.2 自定义主评论配置
        mode3_comment_card, mode3_comment_layout = make_card_frame("自定义主评论配置（模式3专属）")
        mode3_comment_layout.addWidget(make_field_label("每行一条评论，执行时随机选取一条发送："))
        self._mode3_comments_edit = make_text_edit(
            placeholder="这个产品真的太好用了！\n强烈推荐给大家\n我已经回购三次了"
        )
        self._mode3_comments_edit.setMinimumHeight(100)
        mode3_comment_layout.addWidget(self._mode3_comments_edit)
        self._mode3_cards.append(mode3_comment_card)
        self.content_layout.addWidget(mode3_comment_card)

        # 3.1.3 意向关键词配置
        mode3_keyword_card, mode3_keyword_layout = make_card_frame("意向关键词配置（模式3专属）")
        mode3_keyword_layout.addWidget(make_field_label("每行一个关键词，评论包含任一关键词即判定为意向客户："))
        self._mode3_keywords_edit = make_text_edit(
            placeholder="怎么买\n多少钱\n求链接\n哪里买"
        )
        self._mode3_keywords_edit.setMinimumHeight(100)
        mode3_keyword_layout.addWidget(self._mode3_keywords_edit)
        self._mode3_cards.append(mode3_keyword_card)
        self.content_layout.addWidget(mode3_keyword_card)

        # 3.1.4 自定义楼中楼回复配置
        mode3_reply_card, mode3_reply_layout = make_card_frame("自定义楼中楼回复配置（模式3专属）")
        mode3_reply_layout.addWidget(make_field_label("每行一条回复，执行时随机选取一条发送："))
        self._mode3_replies_edit = make_text_edit(
            placeholder="私信我发你链接\n已私，注意查收\n看我主页置顶"
        )
        self._mode3_replies_edit.setMinimumHeight(100)
        mode3_reply_layout.addWidget(self._mode3_replies_edit)
        self._mode3_cards.append(mode3_reply_card)
        self.content_layout.addWidget(mode3_reply_card)

        # 连接单选按钮信号，控制模式3卡片的显示/隐藏
        self._mode_btn_group.buttonClicked.connect(self._on_mode_changed)
        # 初始化时隐藏模式3卡片
        self._update_mode3_cards_visibility(2)

        # 保存按钮
        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        self.save_btn = make_primary_btn("💾 保存当前配置")
        self.save_btn.clicked.connect(self._on_save)
        btn_row.addWidget(self.save_btn)
        btn_row.addStretch(1)
        self.content_layout.addLayout(btn_row)

    def _on_mode_changed(self, btn):
        """单选按钮切换时更新模式3卡片的可见性。"""
        mode_val = btn.property("value")
        self._update_mode3_cards_visibility(mode_val)

    def _update_mode3_cards_visibility(self, mode_val):
        """根据当前模式更新模式3专属卡片的显示/隐藏。"""
        is_mode3 = (mode_val == 3)
        for card in self._mode3_cards:
            card.setVisible(is_mode3)

    def _load_config(self):
        data = api_get("/config", params={"platform": "douyin"})
        if data.get("success"):
            self._config = data.get("config", {}) or {}
            # 用 config 中的布尔值填充 checkbox
            for field, cb in self._checkboxes.items():
                val = self._config.get(field)
                if isinstance(val, bool):
                    cb.setChecked(val)
            # 加载业务模式
            mode_val = self._config.get("business_mode", 2)
            for rb in self._mode_radios:
                if rb.property("value") == mode_val:
                    rb.setChecked(True)
                    break
            # 加载模式3专属配置
            mode3_comments = self._config.get("mode3_comments", [])
            self._mode3_comments_edit.setPlainText("\n".join(mode3_comments) if mode3_comments else "")
            mode3_keywords = self._config.get("mode3_intent_keywords", [])
            self._mode3_keywords_edit.setPlainText("\n".join(mode3_keywords) if mode3_keywords else "")
            mode3_replies = self._config.get("mode3_replies", [])
            self._mode3_replies_edit.setPlainText("\n".join(mode3_replies) if mode3_replies else "")
            # 更新模式3卡片可见性
            self._update_mode3_cards_visibility(mode_val)
        else:
            self.set_status(f"加载配置失败：{data.get('message', '')}", "danger")

    def _on_save(self):
        """保存配置：先异步拉取最新配置（避免跨页面缓存覆写），再合并本页字段后 POST。"""
        self.save_btn.setEnabled(False)
        self.set_status("正在拉取最新配置...", "info")
        worker = ApiWorker("GET", "/config", params={"platform": "douyin"})
        worker.result_ready.connect(self._on_latest_config_loaded)
        worker.start()
        self._worker = worker  # 防 GC

    def _on_latest_config_loaded(self, data: dict):
        """最新配置拉取完成：校验后合并本页字段并提交保存。"""
        if not data.get("success"):
            self.save_btn.setEnabled(True)
            self.set_status(f"拉取最新配置失败：{data.get('message', '')}", "danger")
            return
        latest = data.get("config", {}) or {}
        # 校验必填字段存在，避免后端 422
        if not latest.get("search_keywords"):
            self.save_btn.setEnabled(True)
            self.set_status("服务端配置不完整（缺少 search_keywords），无法保存", "danger")
            return
        self._config = latest  # 更新本地缓存为最新值
        # 基于最新配置合并本页字段
        payload = dict(latest)
        for field, cb in self._checkboxes.items():
            payload[field] = cb.isChecked()
        for rb in self._mode_radios:
            if rb.isChecked():
                payload["business_mode"] = rb.property("value")
                break
        # 模式3专属配置
        payload["mode3_comments"] = [
            line.strip() for line in self._mode3_comments_edit.toPlainText().splitlines()
            if line.strip()
        ]
        payload["mode3_intent_keywords"] = [
            line.strip() for line in self._mode3_keywords_edit.toPlainText().splitlines()
            if line.strip()
        ]
        payload["mode3_replies"] = [
            line.strip() for line in self._mode3_replies_edit.toPlainText().splitlines()
            if line.strip()
        ]
        self.set_status("保存中...", "info")
        worker = ApiWorker("POST", "/config", json_body=payload,
                           params={"platform": "douyin"})
        worker.result_ready.connect(self._on_save_done)
        worker.start()
        self._worker = worker  # 防 GC

    def _on_save_done(self, data: dict):
        self.save_btn.setEnabled(True)
        if data.get("success"):
            self.set_status("配置已保存", "success")
        else:
            self.set_status(f"保存失败：{data.get('message', '')}", "danger")
