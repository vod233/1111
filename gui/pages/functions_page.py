"""智能员工功能自主选择页：勾选 智能员工执行任务时启用的功能。"""
from PySide6.QtGui import QDoubleValidator, QIntValidator
from PySide6.QtWidgets import QHBoxLayout, QLabel

from .common import (
    BasePage, api_get, ApiWorker,
    make_card_frame, make_primary_btn, make_checkbox, make_radio_group,
    make_text_edit, make_line_edit, make_field_label, c, font,
)


class FunctionsPage(BasePage):
    """智能员工功能自主选择页。"""

    def __init__(self, parent=None):
        super().__init__(
            title="智能员工功能自主选择",
            subtitle="智能员工执行任务时，将严格按照下方从上到下的顺序执行已勾选功能。",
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
                {"value": 4, "label": "模式4：搜索→视频→作者主页→粉丝数判断→私信"},
                {"value": 5, "label": "模式5：智能深度挖掘客户（智能评论 + 智能意向识别 + 楼中楼回复 + 同步私信）"},
            ],
            default=2,
        )
        # 为每个 radio 设置 objectName 以便外部定位（rb_mode_1 / rb_mode_2 / rb_mode_3）
        for rb in self._mode_radios:
            val = rb.property("value")
            rb.setObjectName(f"rb_mode_{val}")
        mode_layout.addWidget(self._mode_group_box)
        self.content_layout.addWidget(mode_card)

        # ===== 模式3 专属配置卡片（默认隐藏，切换到模式3 时显示） =====
        self._build_mode3_card()
        # ===== 模式4 专属配置卡片（默认隐藏，切换到模式4 时显示） =====
        self._build_mode4_card()
        # ===== 模式5 专属配置卡片（默认隐藏，切换到模式5 时显示） =====
        self._build_mode5_card()
        # 联动显示逻辑：监听 radio 切换
        self._mode_btn_group.buttonToggled.connect(self._on_mode_toggled)
        # 初始隐藏模式3/模式4/模式5 卡片（默认模式2）
        self._apply_mode_visibility(2)

        # 保存按钮
        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        self.save_btn = make_primary_btn("💾 保存当前配置")
        self.save_btn.clicked.connect(self._on_save)
        btn_row.addWidget(self.save_btn)
        btn_row.addStretch(1)
        self.content_layout.addLayout(btn_row)

    def _build_mode3_card(self):
        """构建模式3 专属配置卡片（4 个核心控件）。"""
        self.mode3_card, mode3_layout = make_card_frame("模式3 专属配置：自定义评论截流")

        # 提示说明
        hint = QLabel(
            "执行流程：搜索关键词 → 进入第一个视频 → 打开评论区 → "
            "发送自定义主评论 → 滚动识别意向客户 → 发送自定义楼中楼回复 → "
            "关闭评论区 → 下滑切换下一个视频"
        )
        hint.setFont(font(11))
        hint.setStyleSheet(f"color: {c('text_tertiary')}; background: transparent;")
        hint.setWordWrap(True)
        mode3_layout.addWidget(hint)

        # 1. 自定义主评论配置（QPlainTextEdit，按行分割，随机选取一条发送）
        mode3_layout.addWidget(make_field_label("自定义主评论（每行一条，执行时随机选取一条发送）："))
        self.te_mode3_main_comments = make_text_edit(
            placeholder="这条主评论很赞\n再来一条主评论\n（每行一条，随机选取）"
        )
        self.te_mode3_main_comments.setObjectName("te_mode3_main_comments")
        self.te_mode3_main_comments.setMinimumHeight(100)
        mode3_layout.addWidget(self.te_mode3_main_comments)

        # 2. 意向关键词配置（QPlainTextEdit，包含匹配）
        mode3_layout.addWidget(make_field_label(
            "意向关键词（每行一条，包含匹配：评论中包含任一关键词即视为意向客户）："
        ))
        self.te_mode3_keywords = make_text_edit(
            placeholder="怎么买\n多少钱\n求链接\n（每行一条关键词）"
        )
        self.te_mode3_keywords.setObjectName("te_mode3_keywords")
        self.te_mode3_keywords.setMinimumHeight(100)
        mode3_layout.addWidget(self.te_mode3_keywords)

        # 3. 自定义楼中楼回复配置（QPlainTextEdit，按行分割，随机选取一条发送）
        mode3_layout.addWidget(make_field_label(
            "自定义楼中楼回复（每行一条，执行时随机选取一条回复意向客户）："
        ))
        self.te_mode3_reply_pool = make_text_edit(
            placeholder="已私信你详细方案\n加我V：xxxx 详细聊\n（每行一条回复）"
        )
        self.te_mode3_reply_pool.setObjectName("te_mode3_reply_pool")
        self.te_mode3_reply_pool.setMinimumHeight(100)
        mode3_layout.addWidget(self.te_mode3_reply_pool)

        # 4. 意向识别评论总数上限（QLineEdit，限数字）
        # 语义：每个视频要扫描多少条评论来识别意向客户，达到上限或滑到底部即停止
        max_count_row = QHBoxLayout()
        max_count_row.addWidget(make_field_label("意向识别评论总数："))
        self.le_mode3_max_intent_count = make_line_edit(placeholder="100")
        self.le_mode3_max_intent_count.setObjectName("le_mode3_max_intent_count")
        # 限数字输入（QIntValidator 1~9999）
        self.le_mode3_max_intent_count.setValidator(QIntValidator(1, 9999))
        self.le_mode3_max_intent_count.setMaxLength(4)
        self.le_mode3_max_intent_count.setText("100")
        self.le_mode3_max_intent_count.setMaximumWidth(120)
        max_count_row.addWidget(self.le_mode3_max_intent_count)
        max_count_row.addWidget(QLabel(
            "（每个视频扫描评论的总数上限：从上到下逐条识别，达到该数或滑到底部即停止；"
            "其中命中关键词的评论才发楼中楼回复。例如设100，评论区80条→扫80条）"
        ))
        max_count_row.addStretch(1)
        mode3_layout.addLayout(max_count_row)

        # 5. 滚动审查阶段超时秒数（QLineEdit，限数字）
        # 语义：从"开始滚动审查"起算的超时秒数，独立于全局 max_seconds_per_video
        timeout_row = QHBoxLayout()
        timeout_row.addWidget(make_field_label("滚动审查超时秒数："))
        self.le_mode3_review_timeout = make_line_edit(placeholder="300")
        self.le_mode3_review_timeout.setObjectName("le_mode3_review_timeout")
        # 限数字输入（QIntValidator 30~3600，最小 30s 最大 1 小时）
        self.le_mode3_review_timeout.setValidator(QIntValidator(30, 3600))
        self.le_mode3_review_timeout.setMaxLength(4)
        self.le_mode3_review_timeout.setText("300")
        self.le_mode3_review_timeout.setMaximumWidth(120)
        timeout_row.addWidget(self.le_mode3_review_timeout)
        timeout_row.addWidget(QLabel(
            "（每个视频滚动审查阶段的超时秒数，从开始扫描起算；"
            "默认 300 秒=5 分钟，扫描 100 条评论足够；"
            "若评论区评论多、命中后回复慢导致超时可调大）"
        ))
        timeout_row.addStretch(1)
        mode3_layout.addLayout(timeout_row)

        self.content_layout.addWidget(self.mode3_card)

    def _build_mode4_card(self):
        """构建模式4 专属配置卡片（私信粉丝数控制选项）。

        模式4 = 模式三前半部分（搜索→筛选→进入视频）+ 模式一后半部分
        （右滑进作者主页→粉丝数判断→私信→返回→下滑下一个视频）。
        模式4 不执行关注，仅判断粉丝数后决定是否私信。
        此卡片仅暴露"私信粉丝数控制选项"，控制作者粉丝数达到多少万时才发送私信。
        """
        self.mode4_card, mode4_layout = make_card_frame("模式4 专属配置：私信粉丝数控制")

        # 提示说明
        hint = QLabel(
            "执行流程（模式三前半 + 模式一后半，不关注）：搜索关键词 → 应用筛选 → 进入第一个视频 → "
            "右滑进入作者主页 → 判断粉丝数是否满足条件 → 满足则私信/不满足则跳过 → "
            "返回视频页 → 下滑切换下一个视频 → 重复上述循环"
        )
        hint.setFont(font(11))
        hint.setStyleSheet(f"color: {c('text_tertiary')}; background: transparent;")
        hint.setWordWrap(True)
        mode4_layout.addWidget(hint)

        # 1. 私信粉丝数控制选项（QLineEdit，限浮点数，单位：万）
        pm_threshold_row = QHBoxLayout()
        pm_threshold_row.addWidget(make_field_label("私信粉丝数控制（万）："))
        self.le_mode4_pm_followers_threshold = make_line_edit(placeholder="1.0")
        self.le_mode4_pm_followers_threshold.setObjectName("le_mode4_pm_followers_threshold")
        # 限浮点数输入（QDoubleValidator 0~9999，2 位小数）
        pm_validator = QDoubleValidator(0.0, 9999.0, 2)
        pm_validator.setNotation(QDoubleValidator.StandardNotation)
        self.le_mode4_pm_followers_threshold.setValidator(pm_validator)
        self.le_mode4_pm_followers_threshold.setMaxLength(8)
        self.le_mode4_pm_followers_threshold.setText("1.0")
        self.le_mode4_pm_followers_threshold.setMaximumWidth(120)
        pm_threshold_row.addWidget(self.le_mode4_pm_followers_threshold)
        pm_threshold_row.addWidget(QLabel(
            "（作者粉丝数达到该阈值才发送私信，单位：万。"
            "例如设 1.0 表示 1 万粉丝以上才私信；设 0 表示对所有作者私信）"
        ))
        pm_threshold_row.addStretch(1)
        mode4_layout.addLayout(pm_threshold_row)

        self.content_layout.addWidget(self.mode4_card)

    def _build_mode5_card(self):
        """构建模式5 专属配置卡片（智能深度挖掘客户）。

        模式5 = 智能生成主评论 + 智能意向识别滚动审查 + 楼中楼智能回复 + 同步私信。
        此卡片暴露：意向识别评论总数上限、滚动审查最大滑动次数、审查阶段超时秒数。
        """
        self.mode5_card, mode5_layout = make_card_frame("模式5 专属配置：智能深度挖掘客户")

        # 提示说明
        hint = QLabel(
            "执行流程：搜索关键词 → 进入第一个视频 → 打开评论区 → "
            "智能生成主评论 → 滚动审查评论（智能意向识别 + 双天花板控制）→ "
            "识别到意向客户 → 楼中楼智能回复 + 同步发送私信 → "
            "关闭评论区 → 下滑切换下一个视频"
        )
        hint.setFont(font(11))
        hint.setStyleSheet(f"color: {c('text_tertiary')}; background: transparent;")
        hint.setWordWrap(True)
        mode5_layout.addWidget(hint)

        # 1. 意向识别评论总数上限（QLineEdit，限数字）
        max_count_row = QHBoxLayout()
        max_count_row.addWidget(make_field_label("意向识别评论总数："))
        self.le_mode5_max_intent_count = make_line_edit(placeholder="50")
        self.le_mode5_max_intent_count.setObjectName("le_mode5_max_intent_count")
        self.le_mode5_max_intent_count.setValidator(QIntValidator(1, 9999))
        self.le_mode5_max_intent_count.setMaxLength(4)
        self.le_mode5_max_intent_count.setText("50")
        self.le_mode5_max_intent_count.setMaximumWidth(120)
        max_count_row.addWidget(self.le_mode5_max_intent_count)
        max_count_row.addWidget(QLabel(
            "（每个视频扫描评论的总数上限：从上到下逐条智能识别，达到该数或滑到底部即停止；"
            "其中智能判定为意向的评论才发楼中楼回复+私信。例如设50，评论区80条→扫50条）"
        ))
        max_count_row.addStretch(1)
        mode5_layout.addLayout(max_count_row)

        # 2. 滚动审查最大滑动次数（QLineEdit，限数字）
        scroll_row = QHBoxLayout()
        scroll_row.addWidget(make_field_label("滚动审查最大滑动次数："))
        self.le_mode5_max_scroll_rounds = make_line_edit(placeholder="30")
        self.le_mode5_max_scroll_rounds.setObjectName("le_mode5_max_scroll_rounds")
        self.le_mode5_max_scroll_rounds.setValidator(QIntValidator(1, 999))
        self.le_mode5_max_scroll_rounds.setMaxLength(3)
        self.le_mode5_max_scroll_rounds.setText("30")
        self.le_mode5_max_scroll_rounds.setMaximumWidth(120)
        scroll_row.addWidget(self.le_mode5_max_scroll_rounds)
        scroll_row.addWidget(QLabel(
            "（每个视频评论区最多向下滑动多少次加载新评论，防止无限滑动。默认30次）"
        ))
        scroll_row.addStretch(1)
        mode5_layout.addLayout(scroll_row)

        # 3. 滚动审查阶段超时秒数（QLineEdit，限数字）
        timeout_row = QHBoxLayout()
        timeout_row.addWidget(make_field_label("滚动审查超时秒数："))
        self.le_mode5_review_timeout = make_line_edit(placeholder="300")
        self.le_mode5_review_timeout.setObjectName("le_mode5_review_timeout")
        self.le_mode5_review_timeout.setValidator(QIntValidator(30, 3600))
        self.le_mode5_review_timeout.setMaxLength(4)
        self.le_mode5_review_timeout.setText("300")
        self.le_mode5_review_timeout.setMaximumWidth(120)
        timeout_row.addWidget(self.le_mode5_review_timeout)
        timeout_row.addWidget(QLabel(
            "（每个视频滚动审查阶段的超时秒数，从开始扫描起算；"
            "默认 300 秒=5 分钟，扫描 50 条评论足够；"
            "若评论区评论多、智能回复慢导致超时可调大）"
        ))
        timeout_row.addStretch(1)
        mode5_layout.addLayout(timeout_row)

        self.content_layout.addWidget(self.mode5_card)

    def _on_mode_toggled(self, button, checked):
        """radio 切换时联动显示/隐藏模式3/4/5 专属卡片。"""
        if not checked:
            return
        mode_val = button.property("value")
        self._apply_mode_visibility(mode_val)

    def _apply_mode_visibility(self, mode_val):
        """根据当前选中的模式显示/隐藏专属配置卡片。

        模式3 选中时：显示模式3 卡片。
        模式4 选中时：显示模式4 卡片。
        模式5 选中时：显示模式5 卡片。
        其他模式选中时：隐藏专属卡片（保留控件内容，切回时仍能看到之前的输入）。
        """
        show_mode3 = (mode_val == 3)
        show_mode4 = (mode_val == 4)
        show_mode5 = (mode_val == 5)
        self.mode3_card.setVisible(show_mode3)
        self.mode4_card.setVisible(show_mode4)
        self.mode5_card.setVisible(show_mode5)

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
            # 应用联动显示
            self._apply_mode_visibility(mode_val)
            # 加载模式3 专属配置
            self._load_mode3_config(self._config)
            # 加载模式4 专属配置
            self._load_mode4_config(self._config)
            # 加载模式5 专属配置
            self._load_mode5_config(self._config)
        else:
            self.set_status(f"加载配置失败：{data.get('message', '')}", "danger")

    def _load_mode3_config(self, config: dict):
        """从配置字典加载模式3 专属字段到控件。"""
        # 自定义主评论
        main_comments = config.get("mode3_main_comments", [])
        if isinstance(main_comments, list):
            self.te_mode3_main_comments.setPlainText(
                "\n".join(str(s) for s in main_comments)
            )
        elif isinstance(main_comments, str):
            self.te_mode3_main_comments.setPlainText(main_comments)
        # 意向关键词
        keywords = config.get("mode3_keywords", [])
        if isinstance(keywords, list):
            self.te_mode3_keywords.setPlainText(
                "\n".join(str(s) for s in keywords)
            )
        elif isinstance(keywords, str):
            self.te_mode3_keywords.setPlainText(keywords)
        # 楼中楼回复池
        reply_pool = config.get("mode3_reply_pool", [])
        if isinstance(reply_pool, list):
            self.te_mode3_reply_pool.setPlainText(
                "\n".join(str(s) for s in reply_pool)
            )
        elif isinstance(reply_pool, str):
            self.te_mode3_reply_pool.setPlainText(reply_pool)
        # 意向识别评论总数上限
        max_count = config.get("mode3_max_intent_count", 100)
        try:
            max_count_int = int(max_count) if max_count else 100
            if max_count_int <= 0:
                max_count_int = 100
        except (TypeError, ValueError):
            max_count_int = 100
        self.le_mode3_max_intent_count.setText(str(max_count_int))

        # 滚动审查阶段超时秒数
        review_timeout = config.get("mode3_review_timeout_seconds", 300)
        try:
            review_timeout_int = int(review_timeout) if review_timeout else 300
            if review_timeout_int < 30:
                review_timeout_int = 300
        except (TypeError, ValueError):
            review_timeout_int = 300
        self.le_mode3_review_timeout.setText(str(review_timeout_int))

    def _collect_mode3_payload(self) -> dict:
        """从控件收集模式3 专属字段，返回待合并到 payload 的字典。"""
        # 主评论：按行分割，过滤空行
        main_lines = [
            line.strip()
            for line in self.te_mode3_main_comments.toPlainText().split("\n")
            if line.strip()
        ]
        # 意向关键词：按行分割，过滤空行
        kw_lines = [
            line.strip()
            for line in self.te_mode3_keywords.toPlainText().split("\n")
            if line.strip()
        ]
        # 楼中楼回复池：按行分割，过滤空行
        reply_lines = [
            line.strip()
            for line in self.te_mode3_reply_pool.toPlainText().split("\n")
            if line.strip()
        ]
        # 阈值：解析为 int，非法值降级为 100
        try:
            max_count = int(self.le_mode3_max_intent_count.text().strip()) or 100
            if max_count <= 0:
                max_count = 100
        except (TypeError, ValueError):
            max_count = 100
        # 审查阶段超时秒数：解析为 int，非法值降级为 300
        try:
            review_timeout = int(self.le_mode3_review_timeout.text().strip()) or 300
            if review_timeout < 30:
                review_timeout = 300
        except (TypeError, ValueError):
            review_timeout = 300
        return {
            "mode3_main_comments": main_lines,
            "mode3_keywords": kw_lines,
            "mode3_reply_pool": reply_lines,
            "mode3_max_intent_count": max_count,
            "mode3_review_timeout_seconds": review_timeout,
        }

    def _load_mode4_config(self, config: dict):
        """从配置字典加载模式4 专属字段到控件。"""
        # 私信粉丝数阈值（单位：万），默认 1.0
        pm_threshold = config.get("mode4_pm_followers_threshold", 1.0)
        try:
            pm_threshold_val = float(pm_threshold) if pm_threshold is not None and pm_threshold != "" else 1.0
            if pm_threshold_val < 0:
                pm_threshold_val = 1.0
        except (TypeError, ValueError):
            pm_threshold_val = 1.0
        self.le_mode4_pm_followers_threshold.setText(str(pm_threshold_val))

    def _collect_mode4_payload(self) -> dict:
        """从控件收集模式4 专属字段，返回待合并到 payload 的字典。"""
        # 私信粉丝数阈值：解析为 float，非法值降级为 1.0
        try:
            pm_threshold = float(self.le_mode4_pm_followers_threshold.text().strip())
            if pm_threshold < 0:
                pm_threshold = 1.0
        except (TypeError, ValueError):
            pm_threshold = 1.0
        return {
            "mode4_pm_followers_threshold": pm_threshold,
        }

    def _load_mode5_config(self, config: dict):
        """从配置字典加载模式5 专属字段到控件。"""
        # 意向识别评论总数上限
        max_count = config.get("mode5_max_intent_count", 50)
        try:
            max_count_int = int(max_count) if max_count else 50
            if max_count_int <= 0:
                max_count_int = 50
        except (TypeError, ValueError):
            max_count_int = 50
        self.le_mode5_max_intent_count.setText(str(max_count_int))

        # 滚动审查最大滑动次数
        max_scroll = config.get("mode5_max_scroll_rounds", 30)
        try:
            max_scroll_int = int(max_scroll) if max_scroll else 30
            if max_scroll_int <= 0:
                max_scroll_int = 30
        except (TypeError, ValueError):
            max_scroll_int = 30
        self.le_mode5_max_scroll_rounds.setText(str(max_scroll_int))

        # 滚动审查阶段超时秒数
        review_timeout = config.get("mode5_review_timeout_seconds", 300)
        try:
            review_timeout_int = int(review_timeout) if review_timeout else 300
            if review_timeout_int < 30:
                review_timeout_int = 300
        except (TypeError, ValueError):
            review_timeout_int = 300
        self.le_mode5_review_timeout.setText(str(review_timeout_int))

    def _collect_mode5_payload(self) -> dict:
        """从控件收集模式5 专属字段，返回待合并到 payload 的字典。"""
        # 意向识别评论总数上限
        try:
            max_count = int(self.le_mode5_max_intent_count.text().strip()) or 50
            if max_count <= 0:
                max_count = 50
        except (TypeError, ValueError):
            max_count = 50
        # 滚动审查最大滑动次数
        try:
            max_scroll = int(self.le_mode5_max_scroll_rounds.text().strip()) or 30
            if max_scroll <= 0:
                max_scroll = 30
        except (TypeError, ValueError):
            max_scroll = 30
        # 审查阶段超时秒数
        try:
            review_timeout = int(self.le_mode5_review_timeout.text().strip()) or 300
            if review_timeout < 30:
                review_timeout = 300
        except (TypeError, ValueError):
            review_timeout = 300
        return {
            "mode5_max_intent_count": max_count,
            "mode5_max_scroll_rounds": max_scroll,
            "mode5_review_timeout_seconds": review_timeout,
        }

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
        # 合并模式3 专属配置
        payload.update(self._collect_mode3_payload())
        # 合并模式4 专属配置
        payload.update(self._collect_mode4_payload())
        # 合并模式5 专属配置
        payload.update(self._collect_mode5_payload())
        # 模式3 选中时校验必填字段
        if payload.get("business_mode") == 3:
            if not payload.get("mode3_main_comments"):
                self.save_btn.setEnabled(True)
                self.set_status("模式3 需配置至少一条自定义主评论", "warning")
                return
            if not payload.get("mode3_keywords"):
                self.save_btn.setEnabled(True)
                self.set_status("模式3 需配置至少一个意向关键词", "warning")
                return
            if not payload.get("mode3_reply_pool"):
                self.save_btn.setEnabled(True)
                self.set_status("模式3 需配置至少一条楼中楼回复", "warning")
                return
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
