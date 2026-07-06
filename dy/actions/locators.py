class TikTokLocators:
    # ==========================================
    # 1. 首页与搜索 (Search & Navigation)
    # ==========================================
    HOME_TAB_TEXT = "首页"
    SEARCH_BTN_DESC = '//*[@content-desc="搜索"]'
    SEARCH_BTN_ID = "com.ss.android.ugc.aweme:id/ki0"
    SEARCH_BTN_DESC_FALLBACK = "搜索"
    SEARCH_CONFIRM_BTN = '//*[@text="搜索"]'
    VIDEO_TAB = '//*[@text="视频"]'
    YOUTH_MODE_CLOSE_TEXT = "我知道了"
    
    # ==========================================
    # 2. 筛选面板 (Filters)
    # ==========================================
    FILTER_PANEL_BTN = '//*[@content-desc="筛选，按钮"]'
    FILTER_PANEL_BTN_FALLBACK = '//*[@text="筛选"]'
    FILTER_OPTION_CONTAINER_ID = "com.ss.android.ugc.aweme:id/yus"
    FILTER_UNSEEN_BTN = '//*[@resource-id="com.ss.android.ugc.aweme:id/yus" and contains(@content-desc, "还未看过")]'
    FILTER_SORT_PANEL_INDICATOR = '//*[@resource-id="com.ss.android.ugc.aweme:id/yus" and contains(@content-desc, "排序")]'

    @staticmethod
    def filter_option_xpath(option_text: str) -> str:
        """筛选选项容器定位（优先 resource-id，兼容多版本抖音）"""
        return f'//*[@resource-id="com.ss.android.ugc.aweme:id/yus" and contains(@content-desc, "{option_text}")]'

    @staticmethod
    def filter_panel_open_indicators() -> list:
        """筛选面板已打开的探针列表（任一命中即判定面板已展开）。
        设计理由：不绑定单一 resource-id，避免抖音升级后 ID 失效导致面板判定失败。
        顺序：从最稳定到最宽松。
        """
        return [
            # 1. 排序选项文案（content-desc 维度，覆盖"最多点赞"/"最新发布"）
            '//*[contains(@content-desc, "最多点赞") or contains(@content-desc, "最新发布")]',
            # 2. 排序选项文案（text 维度，部分版本用 text 而非 content-desc）
            '//*[@text="最多点赞" or @text="最新发布"]',
            # 3. 未观看选项文案
            '//*[@text="还未看过" or contains(@content-desc, "还未看过")]',
            # 4. 面板标题文案
            '//*[@text="筛选"]',
            # 5. 旧版 resource-id 兜底（最后兜底，避免主路径依赖）
            '//*[@resource-id="com.ss.android.ugc.aweme:id/yus"]',
        ]

    @staticmethod
    def filter_option_locators(option_text: str) -> list:
        """筛选选项的多定位器兜底列表（用于点击"最多点赞"/"最新发布"等）。
        :param option_text: 如 "最多点赞" / "最新发布"
        :return: xpath 列表，按优先级排序
        """
        return [
            # 1. resource-id + content-desc（旧版抖音主路径）
            f'//*[@resource-id="com.ss.android.ugc.aweme:id/yus" and contains(@content-desc, "{option_text}")]',
            # 2. 纯 text 匹配（新版抖音常见）
            f'//*[@text="{option_text}"]',
            # 3. content-desc 纯匹配（无 resource-id 绑定）
            f'//*[contains(@content-desc, "{option_text}")]',
            # 4. TextView + text 匹配（限定节点类型，减少误匹配）
            f'//android.widget.TextView[@text="{option_text}"]',
            # 5. 任意节点 + contains text（最宽松兜底）
            f'//*[contains(@text, "{option_text}")]',
        ]

    @staticmethod
    def filter_unseen_locators() -> list:
        """"还未看过"选项的多定位器兜底列表"""
        return [
            '//*[@resource-id="com.ss.android.ugc.aweme:id/yus" and contains(@content-desc, "还未看过")]',
            '//*[@text="还未看过"]',
            '//*[contains(@content-desc, "还未看过")]',
            '//android.widget.TextView[@text="还未看过"]',
            '//*[contains(@text, "还未看过")]',
        ]
    
    # ==========================================
    # 3. 视频列表与特征 (Video List)
    # ==========================================
    VIDEO_DESC_TEXT_VIEW = "//android.widget.TextView"  # 模糊匹配用
    
    # ==========================================
    # 4. 视频级互动 (Video Interaction)
    # ==========================================
    PROFILE_FOLLOW_BTN = "关注"
    LIKE_BTN_DYNAMIC = '//*[contains(@content-desc, "喜欢") and contains(@content-desc, "按钮")]'
    SHARE_BTN_DYNAMIC = '//*[starts-with(@content-desc, "分享") and contains(@content-desc, "按钮")]'
    SHARE_PANEL_CONTAINER = "com.ss.android.ugc.aweme:id/function_container"
    COPY_LINK_BTN = '//*[@text="分享链接" or @text="复制链接"]'
    
    # ==========================================
    # 5. 评论区主入口 (Comment Section Entry)
    # ==========================================
    # 通过 content-desc 规律寻找主评论区按钮
    COMMENT_BTN_DYNAMIC = '//*[contains(@content-desc, "评论") and contains(@content-desc, "按钮")]'
    COMMENT_BTN_FALLBACK = '//*[contains(@content-desc, "评论") or contains(@text, "评论")]'
    COMMENT_INPUT_HINT_1 = "发条评论"
    COMMENT_INPUT_HINT_2 = "说说你的感受"
    COMMENT_INPUT_HINT_3 = "留下你的精彩评论"
    COMMENT_INPUT_HINT_4 = "评论"
    
    # ==========================================
    # 6. 评论列表与卡片解析 (Comment Cards)
    # ==========================================
    COMMENT_LIST_CONTAINER = "com.ss.android.ugc.aweme:id/rlp"
    COMMENT_NO_MORE_TEXT = '//*[@text="暂时没有更多了"]'
    
    # Compose 架构节点 (class_name == "androidx.compose.ui.platform.ComposeView")
    COMPOSE_TEXT_CLASS = "android.widget.TextView"
    
    # 原生 Android 架构节点 (FrameLayout / ViewGroup)
    NATIVE_TITLE_ID = "com.ss.android.ugc.aweme:id/title"
    NATIVE_CONTENT_ID = "com.ss.android.ugc.aweme:id/content"
    NATIVE_TIME_IP_ID = "com.ss.android.ugc.aweme:id/f_n"
    
    # ==========================================
    # 7. 评论发送 (Post Comment)
    # ==========================================
    COMMENT_EDIT_TEXT_CLASS = "android.widget.EditText"
    COMMENT_EDIT_TEXT_XPATH = "//android.widget.EditText"
    COMMENT_SEND_BTN_ID = "com.ss.android.ugc.aweme:id/ero"
    COMMENT_SEND_BTN_IDS = (
        "com.ss.android.ugc.aweme:id/ero",
        "com.ss.android.ugc.aweme:id/btn_send",
        "com.ss.android.ugc.aweme:id/jc=",
        "com.ss.android.ugc.aweme:id/d_3",
        "com.ss.android.ugc.aweme:id/d_4",
    )
    COMMENT_SEND_BTN_TEXT = "发送"
    COMMENT_SEND_BTN_XPATH = '//*[@text="发送" or @content-desc="发送" or contains(@content-desc, "发送")]'
    COMMENT_TEXT_XPATH = "//android.widget.TextView"

    # 评论者头像节点（用于从评论区进入评论者主页，区别于评论文本节点）
    # dump 实测：resource-id=avatar, clickable=true, class="按钮"（自定义中文类名，非 ImageView）
    COMMENTER_AVATAR_ID = "com.ss.android.ugc.aweme:id/avatar"
    COMMENTER_AVATAR_XPATH = '//*[@resource-id="com.ss.android.ugc.aweme:id/avatar" and @clickable="true"]'
    # 评论卡片内容容器（avatar / title / content 均为其子节点）
    COMMENT_CARD_CONTAINER_ID = "com.ss.android.ugc.aweme:id/k4x"
    
    # ==========================================
    # 8. 私信功能 (Private Message)
    # ==========================================
    PM_BTN_DESC = '//*[contains(@content-desc, "私信")]'
    PM_BTN_TEXT = "私信"
    PM_EDIT_TEXT_CLASS = "android.widget.EditText"
    PM_SEND_BTN_IDS = (
        "com.ss.android.ugc.aweme:id/btn_send",
        "com.ss.android.ugc.aweme:id/ero",
        "com.ss.android.ugc.aweme:id/jc=",
        "com.ss.android.ugc.aweme:id/d_3",
        "com.ss.android.ugc.aweme:id/d_4",
        "com.ss.android.ugc.aweme:id/jbb",
    )
    PM_SEND_BTN_ID = PM_SEND_BTN_IDS[0]
    PM_SEND_BTN_XPATH = '//*[@text="发送" or @content-desc="发送" or contains(@content-desc, "发送")]'

    # 评论者主页私信按钮（dump 实测：可点击父容器 zbl，图标本体 zbk 不可点击）
    COMMENTER_PM_BTN_ID = "com.ss.android.ugc.aweme:id/zbl"
    COMMENTER_PM_BTN_XPATH = '//*[@resource-id="com.ss.android.ugc.aweme:id/zbl"]'
    # 兜底：通过图标 content-desc="私信" 取其可点击父容器
    COMMENTER_PM_BTN_PARENT_XPATH = '//*[@resource-id="com.ss.android.ugc.aweme:id/zbk"]/..'
    # 私信聊天页输入框专属 id（dump 实测）
    PM_EDIT_TEXT_ID = "com.ss.android.ugc.aweme:id/msg_et"
    PM_CLICKABLE_XPATH = '//*[@clickable="true"]'
    PM_MESSAGE_TEXT_XPATH = "//android.widget.TextView"
    PM_SEND_FAILURE_TEXTS = (
        "无法发送消息",
        "发送失败",
        "消息发送失败",
        "隐私设置",
        "对方拒收",
        "操作频繁",
        "稍后再试",
        "被对方拉黑",
    )
