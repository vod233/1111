import time
import logging
from .base_action import BaseAction
from .locators import TikTokLocators as L

logger = logging.getLogger(__name__)

class EnsureHomeAction(BaseAction):
    """确保抖音已打开并处于可以搜索的状态 (包含处理青少年模式弹窗)"""
    _VIDEO_CONTEXT_MENU_MARKERS = ("不感兴趣", "倍速", "清屏播放", "识别图片", "添加至稍后再看")
    _CLOSABLE_OVERLAY_MARKERS = ("关闭", "分享名片", "发私信", "设置备注", "特别关注", "取消关注")

    def _dismiss_video_context_menu_if_present(self):
        if any(self.d(text=marker).exists(timeout=0.4) for marker in self._VIDEO_CONTEXT_MENU_MARKERS):
            logger.warning("检测到抖音视频长按菜单，执行返回关闭")
            try:
                width, height = self.d.window_size()
                self.human_click(int(width * 0.5), int(height * 0.12), jitter_range=4)
                self.human_sleep('fast')
            except Exception:
                pass
            if any(self.d(text=marker).exists(timeout=0.2) for marker in self._VIDEO_CONTEXT_MENU_MARKERS):
                self.d.press("back")
            self.human_sleep('fast')
            return True
        return False

    def execute(self):
        for i in range(10):
            if self._dismiss_video_context_menu_if_present():
                continue

            if any(self.d(text=marker).exists(timeout=0.2) for marker in self._CLOSABLE_OVERLAY_MARKERS):
                logger.warning("检测到可关闭浮层，执行返回关闭")
                self.d.press("back")
                self.human_sleep('fast')
                continue

            if self.d(text=L.HOME_TAB_TEXT).exists(timeout=0.5) or self.d.xpath(L.SEARCH_BTN_DESC).exists:
                logger.info("✅ 抖音首页加载成功")
                self.human_sleep('normal')
                return True
            
            if self.d(text=L.YOUTH_MODE_CLOSE_TEXT).exists(timeout=0.5):
                self.d(text=L.YOUTH_MODE_CLOSE_TEXT).click()
                logger.info("已跳过青少年模式弹窗")
                
            logger.info(f"等待首页加载中... ({i+1}/10)")
            self.human_sleep('normal')
        return False

class EnterSearchAction(BaseAction):
    """进入搜索框并输入关键词，随后切换到视频页签"""
    def execute(self, keyword):
        logger.info(f"正在搜索关键词: {keyword}")
        
        # 1. 多级兜底点击搜索按钮
        try:
            if self.d.xpath(L.SEARCH_BTN_DESC).click_exists(timeout=5):
                logger.info("通过 XPath 成功点击搜索按钮")
                self.human_sleep('normal')
            else:
                search_btn_id = self.d(resourceId=L.SEARCH_BTN_ID)
                if search_btn_id.exists(timeout=3):
                    search_btn_id.click()
                    logger.info("通过 ID 兜底点击成功")
                    self.human_sleep('normal')
                else:
                    search_desc = self.d(description=L.SEARCH_BTN_DESC_FALLBACK)
                    if search_desc.exists(timeout=2):
                        search_desc.click()
                        logger.info("通过 Description 兜底点击成功")
                        self.human_sleep('normal')
                    else:
                        logger.warning("所有点击方式均告失败，尝试坐标点击兜底")
                        sw, sh = self.d.window_size()
                        self.human_click(sw - 80, 80)
                        self.human_sleep('normal')
        except Exception as e:
            logger.error(f"点击搜索按钮异常: {e}")
            sw, sh = self.d.window_size()
            self.human_click(sw - 80, 80)
            self.human_sleep('normal')

        # 2. 输入搜索内容
        self.d.set_fastinput_ime(True)
        try:
            self.d.clear_text()
        except Exception as e:
            logger.warning(f"clear_text() 发生异常 ({e})，尝试发送删除按键兜底")
            for _ in range(20):
                self.d.press("del")
        
        self.d.send_keys(keyword)
        self.d.set_fastinput_ime(False)
        self.human_sleep('fast')
        
        confirm_btn = self.d.xpath(L.SEARCH_CONFIRM_BTN)
        if confirm_btn.wait(timeout=5):
            confirm_btn.click()
            self.human_sleep('page_load')
        else:
            self.d.send_action("search")
            self.human_sleep('page_load')

        # 3. 切换到视频页签
        video_tab = self.d.xpath(L.VIDEO_TAB)
        if video_tab.wait(timeout=5):
            video_tab.click()
            logger.info("成功切换到'视频'页签")
            self.human_sleep('normal')
            return True
        else:
            logger.warning("未找到'视频'页签按钮")
            return False

class ApplyFiltersAction(BaseAction):
    """打开并应用搜索结果的筛选条件

    稳定性加固说明（v2）：
    - 面板打开判定：从"单一 xpath"改为"多探针任一命中"，避免抖音升级后 ID 失效导致漏判
    - 选项点击：从"单一 resource-id 定位器"改为"5 级兜底定位器列表"，按优先级依次尝试
    - 动画等待：极速测试模式下也强制 sleep 0.4s 等待面板展开动画，避免 0.05s 检测失效
    - 已选中判定：保留 content-desc "已选中，"前缀检测，同时支持 text 维度兜底
    """

    # 筛选面板展开动画固定等待时间（秒）。
    # 即使极速测试模式也强制等待，避免动画未完成就检测导致漏判。
    PANEL_ANIMATION_WAIT = 0.4
    # 选项点击后等待状态生效的固定时间
    OPTION_CLICK_WAIT = 0.3

    def _is_option_selected(self, xpath_node) -> bool:
        """判断选项是否已选中。
        多维度检测：content-desc "已选中，"前缀 + text "已选中"前缀 + selected 属性
        """
        try:
            info = xpath_node.info
            desc = info.get('contentDescription', '') or info.get('content-desc', '') or ''
            text = info.get('text', '') or ''
            if desc.startswith('已选中，') or text.startswith('已选中'):
                return True
            if info.get('selected', False):
                return True
            return False
        except Exception:
            return False

    def _wait_for_panel_open(self, timeout: float = 2.0) -> bool:
        """多探针检测筛选面板是否已展开。任一探针命中即判定为已打开。"""
        import time as _time
        indicators = L.filter_panel_open_indicators()
        start = _time.time()
        while _time.time() - start < timeout:
            for xpath in indicators:
                try:
                    if self.d.xpath(xpath).exists:
                        return True
                except Exception:
                    continue
            _time.sleep(0.15)
        return False

    def _click_option_by_locators(self, locators: list, option_label: str, click_timeout: float = 2.0) -> bool:
        """按优先级依次尝试多个定位器，首个命中即点击。
        :param locators: xpath 列表（按优先级排序）
        :param option_label: 选项标签（仅用于日志）
        :param click_timeout: 首个定位器的等待超时
        :return: 是否点击成功
        """
        for idx, xpath in enumerate(locators):
            try:
                node = self.d.xpath(xpath)
                # 首个定位器给足等待时间，后续兜底定位器快速探测
                wait_t = click_timeout if idx == 0 else 0.5
                if not node.wait(timeout=wait_t):
                    continue
                # 已选中则跳过
                if self._is_option_selected(node):
                    logger.info(f"筛选选项[{option_label}]已是选中状态，跳过点击（定位器#{idx+1}）")
                    return True
                # 点击
                node.click()
                logger.info(f"已点击筛选选项[{option_label}]（定位器#{idx+1} 命中）")
                # 固定等待状态生效（不依赖 human_sleep，避免极速模式过快）
                time.sleep(self.OPTION_CLICK_WAIT)
                # 二次确认选中状态
                for _ in range(6):
                    time.sleep(0.15)
                    if self._is_option_selected(self.d.xpath(xpath)):
                        logger.info(f"✓ 已确认选中: {option_label}")
                        return True
                # 选中状态未确认但点击已执行，仍认为成功（部分版本不更新 content-desc）
                logger.warning(f"⚠️ [{option_label}]点击后未确认选中状态，按成功处理")
                return True
            except Exception as exc:
                logger.debug(f"定位器#{idx+1}点击[{option_label}]异常: {exc}")
                continue
        logger.warning(f"所有定位器均未命中筛选选项[{option_label}]")
        return False

    def _click_filter_option(self, option_text: str, wait_timeout: float = 2.0) -> bool:
        """点击筛选选项（多定位器兜底版）"""
        locators = L.filter_option_locators(option_text)
        return self._click_option_by_locators(locators, option_text, wait_timeout)

    def _click_unseen_option(self) -> bool:
        """点击"还未看过"选项（多定位器兜底版）"""
        locators = L.filter_unseen_locators()
        return self._click_option_by_locators(locators, "还未看过", 1.5)

    def execute(self, sort_mode: str = None):
        # 兼容 BaseAction 动态属性传递：run_action(sort_mode=xxx) 会把 sort_mode
        # setattr 成实例属性，execute 签名拿不到该值（perform 不转发 kwargs），
        # 因此这里优先读取 self.sort_mode，回退到默认 "latest"。
        if sort_mode is None:
            sort_mode = getattr(self, "sort_mode", None) or "latest"
        if sort_mode not in ("latest", "most_liked"):
            sort_mode = "latest"
        sort_text = "最多点赞" if sort_mode == "most_liked" else "最新发布"
        logger.info(f">>> 自动化配对成功：模式[{sort_mode}] -> 点击按钮[{sort_text}] <<<")

        # ===== Step 1: 定位筛选按钮（多定位器兜底）=====
        filter_btn = self.d.xpath(L.FILTER_PANEL_BTN)
        if not filter_btn.wait(timeout=4):
            logger.warning("筛选按钮主定位器未命中，尝试兜底定位器")
            filter_btn = self.d.xpath(L.FILTER_PANEL_BTN_FALLBACK)
            if not filter_btn.wait(timeout=2):
                logger.error("未找到筛选按钮，无法设置排序工作流")
                return False

        bounds = filter_btn.info['bounds']
        cx = int((bounds['left'] + bounds['right']) / 2)
        cy = int((bounds['top'] + bounds['bottom']) / 2)

        # ===== Step 2: 点击筛选按钮 + 多探针检测面板打开（最多重试 3 次）=====
        panel_opened = False
        for attempt in range(3):
            self.human_click(cx, cy)
            # 强制等待面板展开动画（即使极速测试模式也等待）
            time.sleep(self.PANEL_ANIMATION_WAIT)
            if self._wait_for_panel_open(timeout=1.5):
                logger.info(f"筛选面板已打开（尝试 {attempt+1}/3）")
                panel_opened = True
                break
            logger.warning(f"筛选面板未打开，重试 (尝试 {attempt+1}/3)")

        if not panel_opened:
            logger.error("筛选面板 3 次重试均未打开，放弃筛选")
            return False

        # ===== Step 3: 点击排序选项（多定位器兜底）=====
        sort_clicked = self._click_filter_option(sort_text)

        # ===== Step 4: 点击"还未看过"选项（多定位器兜底）=====
        unseen_clicked = self._click_unseen_option()
        if not unseen_clicked:
            logger.warning("未观看选项未能点击，继续执行（非致命）")

        # ===== Step 5: 关闭筛选面板 =====
        self.human_sleep('normal')

        # 尝试方式1：点击面板外区域收起
        panel_still_open = False
        try:
            # 用多探针检测面板是否仍打开
            for xpath in L.filter_panel_open_indicators():
                if self.d.xpath(xpath).exists:
                    panel_still_open = True
                    break
        except Exception:
            pass

        if panel_still_open:
            logger.info("面板仍打开，点击外部区域收起")
            w, h = self.d.window_size()
            self.human_click(int(w * 0.5), int(h * 0.3), jitter_range=10)
            time.sleep(self.PANEL_ANIMATION_WAIT)

        # 尝试方式2：再次点击筛选按钮切换面板状态（兜底）
        start_wait = time.time()
        while time.time() - start_wait < 5:
            still_open = False
            try:
                for xpath in L.filter_panel_open_indicators():
                    if self.d.xpath(xpath).exists:
                        still_open = True
                        break
            except Exception:
                pass
            if not still_open:
                break
            self.human_click(cx, cy)
            time.sleep(self.OPTION_CLICK_WAIT)

        # ===== Step 6: 确认回到搜索结果页 =====
        if self.d.xpath(L.VIDEO_TAB).wait(timeout=1):
            pass

        self.human_sleep('normal')
        if sort_clicked:
            logger.info(f"--- 工作流切换完全执行：{sort_text} ---")
        else:
            logger.warning(f"--- 工作流切换未完成：{sort_text} 未被点击 ---")
        return sort_clicked

class EnterFirstVideoAction(BaseAction):
    """进入第一个全屏视频"""
    # 抖音广告视频页常见标识文案（出现任意一个即判定为广告页，需返回跳过）
    _AD_PAGE_MARKERS = (
        "广告", "查看详情", "下载应用", "立即下载",
        "了解更多", "去应用商店", "下载游戏", "立即安装",
    )

    def _is_ad_video_page(self):
        """检测当前是否进入了广告视频页。

        抖音广告视频与正常视频 UI 一致（都有 SHARE/COMMENT 按钮），
        但会多出"广告""查看详情""立即下载"等标识，需主动检测避免
        在广告视频里跑完整套互动（点赞/评论/私信全打在广告上）。
        """
        for marker in self._AD_PAGE_MARKERS:
            try:
                if self.d(text=marker).exists(timeout=0.2):
                    return True
            except Exception:
                continue
        return False

    def execute(self):
        logger.info("正在定位第一个视频...")
        start_wait = time.time()
        while time.time() - start_wait < 8:
            nodes = self.d.xpath(L.VIDEO_DESC_TEXT_VIEW).all()
            for node in nodes:
                text = node.text
                if text and (len(text) > 10 or "#" in text):
                    logger.info(f"识别到视频文案: {text[:20]}...")
                    node.click()
                    self.human_sleep('normal')
                    # 广告视频页检测：进入广告页立即返回，避免后续误互动
                    if self._is_ad_video_page():
                        logger.warning("进入的是广告视频，返回跳过")
                        try:
                            self.d.press("back")
                            self.human_sleep('fast')
                        except Exception:
                            pass
                        return False
                    return True
            self.human_sleep('fast')

        logger.warning("未找到特征文案，尝试点击默认视频位置")
        w, h = self.d.window_size()
        self.human_click(int(w * 0.3), int(h * 0.4), jitter_range=15)
        self.human_sleep('normal')
        # 坐标兜底点击后同样要做广告页检测
        if self._is_ad_video_page():
            logger.warning("坐标兜底进入的是广告视频，返回跳过")
            try:
                self.d.press("back")
                self.human_sleep('fast')
            except Exception:
                pass
            return False
        return len(self.d.xpath(L.SHARE_BTN_DYNAMIC).all()) > 0 or len(self.d.xpath(L.COMMENT_BTN_DYNAMIC).all()) > 0

class SwipeNextVideoAction(BaseAction):
    """全屏模式下向下滑动到下一个视频（贝塞尔曲线人性化滑动）"""
    def execute(self):
        width, height = self.d.window_size()
        # 使用贝塞尔曲线滑动，起止点带随机偏移
        sx = width // 2 + __import__('random').randint(-20, 20)
        sy = int(height * 0.8) + __import__('random').randint(-10, 10)
        ex = width // 2 + __import__('random').randint(-20, 20)
        ey = int(height * 0.2) + __import__('random').randint(-10, 10)
        self.human_swipe_curve(sx, sy, ex, ey)
        self.human_sleep('fast')
        return True

class ResetToSearchAction(BaseAction):
    """返回 5 次以重置到首页状态"""
    def execute(self):
        logger.info("执行 5 次返回以重置到首页状态...")
        for i in range(5):
            self.d.press("back")
            self.human_sleep('fast', custom_range=(0.8, 1.8))
        return True
