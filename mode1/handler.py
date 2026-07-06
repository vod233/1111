"""模式1 核心业务逻辑：作者私信流。

完整操作步骤（对齐用户要求）：
    步骤1: 打开抖音              （上游 _video_loop）
    步骤2: 点击搜索框            （上游 EnterSearchAction）
    步骤3: 搜索关键词            （上游 EnterSearchAction）
    步骤4: 根据用户设置的排序进行筛选 （上游 ApplyFiltersAction）
    步骤5: 点击第一个视频        （上游 EnterFirstVideoAction）
    步骤6: 左滑进入作者主页      （handler → FollowAuthorAction 左滑）
    步骤7: 判断粉丝数是否私信    （handler → FollowAuthorAction 取粉丝数+阈值判断）
    步骤8: 返回视频页            （handler → FollowAuthorAction 返回）
    说明: 关注是私信的隐含前提（抖音陌生人私信需先关注），包含在步骤7内。

调用契约：
    handler = Mode1Handler(task_flow)
    handler.execute(video_id, video_title, video_started_at)

上游链路（步骤1-5）由 task_runner._video_loop 负责，handler 仅接管
"步骤6 左滑 → 步骤7 判断粉丝数是否私信 → 步骤8 返回"段；
结束后由 _video_loop 调用 SwipeNextVideoAction 触发 d.swipe() 切换视频。

严禁评论相关调用：模式1 与评论截流链路完全隔离，不触发
OpenCommentSectionAction / PostCommentAction 等评论动作。
"""
from __future__ import annotations

import datetime
import logging
import random
import re

# 复用模式2 已成熟的动作类（代码绝对复用）
# 注意：FollowAuthorAction 同时被模式四使用，禁止修改父类；
# 模式一专属逻辑通过子类 Mode1AuthorAction 重写 execute() 实现。
from dy.actions.interaction import FollowAuthorAction
from dy.actions.locators import TikTokLocators as L

logger = logging.getLogger(__name__)


def _now_str() -> str:
    """当前时间字符串，用于 action_event 时间戳（与 task_runner._now_str 对齐）。"""
    return datetime.datetime.now().strftime("%H:%M:%S")


class Mode1AuthorAction(FollowAuthorAction):
    """模式一专属：右滑进作者主页 + 关注 + 私信（带到达验证）。

    与父类 FollowAuthorAction 的差异（仅作用于模式一，不影响模式四）：
        1. 滑动 duration 从 0.10-0.16s 提升至 0.35-0.55s，避免被识别为 fling
        2. Y 坐标从 h/2 上移到 h*0.38，避开视频热区（双击点赞/长按菜单）
        3. 滑动后强制验证到达作者主页（检测"粉丝/获赞/作品/关注/私信"标签）
        4. 验证失败时重滑 1 次，仍未到则跳过关注/私信
        5. 关注按钮未找到时区分"已关注"和"未到主页"，不再误判为"已关注"继续私信

    全局变量保护：所有新增常量/方法均加 _m1 后缀，不修改父类任何属性。
    """

    # 模式一专属：作者主页到达验证关键词（≥2 个命中才算到达）
    _M1_PROFILE_MARKERS = ("粉丝", "获赞", "作品", "关注", "私信")

    # 模式一专属：已关注文案列表
    _M1_FOLLOWED_TEXTS = ("已关注", "互相关注", "已互关")

    def execute(self):
        """执行模式一：左滑进主页 → 验证到达 → 取粉丝数 → 关注 → 私信 → 多层级返回。

        重构要点（仅作用于模式一，不影响父类与模式四）：
            1. 滑动轨迹严格限制在屏幕中央"安全黄金区"（y=0.45~0.55），避开右侧点赞栏与上下热区
            2. 滑动失败兜底：try...except 后改为点击作者头像 / @作者名字进入主页
            3. 进入主页后显式等待粉丝数加载（轮询检测"粉丝"标签出现），避免网络延迟漏读
            4. 私信发送后连续两次 back（退出私信 → 退出主页）；未发送私信则一次 back
        """
        # ===== 步骤1：左滑进入作者主页（安全黄金区 + 头像/@作者名兜底） =====
        entered = self._m1_try_enter_author_profile()

        # ===== 步骤1.5：验证到达作者主页，失败则兜底再试一次 =====
        if not entered or not self._m1_is_on_author_profile():
            logger.warning("[Mode1] 首次左滑未到达作者主页，改用兜底入口重试 1 次")
            # 先 back 一次回视频页（防止已经半进入主页），再走兜底入口
            try:
                self.d.press("back")
                self.human_sleep('fast', custom_range=(0.6, 1.0))
            except Exception:
                pass
            entered = self._m1_try_enter_author_profile()
            if not entered or not self._m1_is_on_author_profile():
                logger.error("[Mode1] 兜底入口仍未到达作者主页，跳过关注/私信")
                # 不在主页，无需返回；但保险起见仍执行一次 back
                try:
                    self.d.press("back")
                    self.human_sleep('fast', custom_range=(0.4, 0.8))
                except Exception:
                    pass
                return {
                    "should_follow": False,
                    "followed": False,
                    "private_message_sent": False,
                    "follower_count": None,
                    "returned_to_video": True,
                }

        # ===== 步骤2：显式等待粉丝数加载 + 提取（修复：网络延迟漏读） =====
        follower_count = self._m1_wait_for_follower_count(timeout=4.0)
        logger.info(f"[Mode1] 作者粉丝数: {follower_count if follower_count else '未知'}")

        # ===== 步骤3：根据阈值判断是否关注 =====
        min_followers = self._get_min_followers_threshold()
        should_follow = True
        followed = False
        if min_followers > 0:
            if follower_count is None:
                logger.warning(f"[Mode1] 作者粉丝数提取失败（已设阈值 {min_followers}），降级策略：继续关注")
            elif follower_count < min_followers:
                logger.info(f"[Mode1] 作者粉丝数({follower_count})低于关注阈值({min_followers})，跳过关注")
                should_follow = False

        # ===== 步骤4：执行关注（修复：未找到按钮不再误判为已关注） =====
        if should_follow:
            follow_btn = self.d(text=L.PROFILE_FOLLOW_BTN, clickable=True)
            if follow_btn.exists(timeout=2):
                follow_btn.click()
                logger.info("[Mode1] 成功点击关注")
                followed = True
                self.human_sleep('normal')
            else:
                if self._m1_already_followed():
                    logger.info("[Mode1] 检测到'已关注/互相关注'文案，判定已关注")
                    followed = True
                else:
                    logger.warning("[Mode1] 未找到'关注'按钮且无'已关注'文案，跳过私信")
                    should_follow = False

        # ===== 步骤5：发送私信（仅当成功关注时） =====
        private_message_sent = False
        if should_follow and followed:
            private_message_sent = self._try_send_private_message(follower_count)

        # ===== 步骤6：多层级返回（修复：私信两次 back，未私信一次 back） =====
        returned_to_video = self._m1_return_by_pm_state(private_message_sent)
        return {
            "should_follow": should_follow,
            "followed": followed,
            "private_message_sent": private_message_sent,
            "follower_count": follower_count,
            "returned_to_video": returned_to_video,
        }

    # ============================================================
    # 模式一专属：左滑进入作者主页（安全黄金区 + 头像/@作者名兜底）
    # ============================================================
    def _m1_try_enter_author_profile(self):
        """左滑进入作者主页，滑动失败时兜底点击作者头像或 @作者名。

        滑动轨迹严格限制在屏幕中央"安全黄金区"：
            - Y 轴：h*0.45 ~ h*0.55（避开右侧点赞栏、上下双击点赞/长按热区）
            - X 轴：w*0.78 → w*0.10（从右向左平稳拖拽）
            - duration：0.40~0.55s（避免被识别为 fling）
        兜底方案（try...except 包裹）：
            - 失败时点击视频右侧作者头像（content-desc 含"头像"或可点击 ImageView）
            - 仍失败则点击底部 @作者名字（@xxx 文本节点）
        """
        w, h = self.d.window_size()
        # 安全黄金区：Y 在屏幕中央 0.50 ± 0.03
        sy_ratio = 0.50 + random.uniform(-0.03, 0.03)
        ey_ratio = sy_ratio  # 水平滑动，起止 Y 一致
        sx = int(w * 0.78) + random.randint(-8, 8)
        sy = int(h * sy_ratio) + random.randint(-6, 6)
        ex = int(w * 0.10) + random.randint(-8, 8)
        ey = int(h * ey_ratio) + random.randint(-6, 6)

        try:
            logger.info(f"[Mode1] 安全黄金区左滑: ({sx},{sy}) -> ({ex},{ey}), y_ratio={sy_ratio:.3f}")
            self.human_swipe_curve(sx, sy, ex, ey, duration=random.uniform(0.40, 0.55))
            self.human_sleep('slow')
            if self._m1_is_on_author_profile():
                return True
        except Exception as exc:
            logger.warning(f"[Mode1] 安全黄金区左滑异常: {exc}")

        # ===== 兜底方案1：点击视频右侧作者头像 =====
        try:
            if self._m1_click_author_avatar():
                self.human_sleep('normal')
                if self._m1_is_on_author_profile():
                    logger.info("[Mode1] 兜底入口(头像)成功进入作者主页")
                    return True
        except Exception as exc:
            logger.warning(f"[Mode1] 点击作者头像兜底异常: {exc}")

        # ===== 兜底方案2：点击底部 @作者名字 =====
        try:
            if self._m1_click_author_at_name():
                self.human_sleep('normal')
                if self._m1_is_on_author_profile():
                    logger.info("[Mode1] 兜底入口(@作者名)成功进入作者主页")
                    return True
        except Exception as exc:
            logger.warning(f"[Mode1] 点击 @作者名兜底异常: {exc}")

        return False

    def _m1_click_author_avatar(self):
        """兜底：点击视频右侧作者头像进入主页。

        抖音视频页右侧头像通常为可点击 ImageView，content-desc 多含"头像"，
        或位于点赞按钮上方。这里采用多探针兜底定位。
        """
        # 探针1：content-desc 含"头像"
        try:
            nodes = self.d.xpath('//*[contains(@content-desc, "头像")]').all()
            for node in nodes:
                if self._m1_node_visible_and_clickable(node):
                    bounds = node.info.get('bounds', {}) or {}
                    cx = int((bounds.get('left', 0) + bounds.get('right', 0)) / 2)
                    cy = int((bounds.get('top', 0) + bounds.get('bottom', 0)) / 2)
                    logger.info(f"[Mode1] 兜底点击作者头像(content-desc): ({cx},{cy})")
                    self.human_click(cx, cy, jitter_range=4)
                    return True
        except Exception:
            pass

        # 探针2：右侧可点击 ImageView（按 X 坐标筛选右半屏）
        try:
            w, h = self.d.window_size()
            nodes = self.d.xpath('//android.widget.ImageView[@clickable="true"]').all()
            right_side = [n for n in nodes if self._m1_node_visible_and_clickable(n)
                          and (n.info.get('bounds', {}).get('left', 0) > int(w * 0.65))]
            if right_side:
                # 取最上方那个（头像通常在右侧栏最上方）
                right_side.sort(key=lambda n: n.info.get('bounds', {}).get('top', 0))
                node = right_side[0]
                bounds = node.info.get('bounds', {}) or {}
                cx = int((bounds.get('left', 0) + bounds.get('right', 0)) / 2)
                cy = int((bounds.get('top', 0) + bounds.get('bottom', 0)) / 2)
                logger.info(f"[Mode1] 兜底点击作者头像(ImageView): ({cx},{cy})")
                self.human_click(cx, cy, jitter_range=4)
                return True
        except Exception:
            pass

        return False

    def _m1_click_author_at_name(self):
        """兜底：点击视频底部 @作者名字进入主页。

        抖音视频页底部文案区通常有 "@作者名" 或 "作者名" 文本节点，
        点击可进入主页。这里通过 @ 前缀或可点击 TextView 兜底定位。
        """
        # 探针1：文本以 @ 开头的可点击节点
        try:
            nodes = self.d.xpath('//android.widget.TextView[@clickable="true"]').all()
            at_nodes = [n for n in nodes if self._m1_node_visible_and_clickable(n)
                        and str(n.info.get('text', '') or '').strip().startswith('@')]
            if at_nodes:
                node = at_nodes[0]
                bounds = node.info.get('bounds', {}) or {}
                cx = int((bounds.get('left', 0) + bounds.get('right', 0)) / 2)
                cy = int((bounds.get('top', 0) + bounds.get('bottom', 0)) / 2)
                logger.info(f"[Mode1] 兜底点击 @作者名: ({cx},{cy}) text={node.info.get('text')}")
                self.human_click(cx, cy, jitter_range=4)
                return True
        except Exception:
            pass

        # 探针2：屏幕左下区域（视频文案区）点击坐标兜底
        try:
            w, h = self.d.window_size()
            # @作者名通常位于屏幕左侧偏下（文案区第一行）
            cx = int(w * 0.18) + random.randint(-6, 6)
            cy = int(h * 0.72) + random.randint(-6, 6)
            logger.info(f"[Mode1] 兜底点击底部作者名坐标: ({cx},{cy})")
            self.human_click(cx, cy, jitter_range=4)
            return True
        except Exception:
            pass

        return False

    @staticmethod
    def _m1_node_visible_and_clickable(node):
        """判断节点是否可见且可点击（用于头像/@作者名兜底筛选）。"""
        try:
            info = node.info
            visible = info.get('visibleToUser', info.get('visible', False))
            enabled = info.get('enabled', False)
            clickable = info.get('clickable', False)
            return bool(visible) and bool(enabled) and bool(clickable)
        except Exception:
            return False

    # ============================================================
    # 模式一专属：显式等待粉丝数加载
    # ============================================================
    def _m1_wait_for_follower_count(self, timeout=4.0):
        """显式等待作者主页"粉丝"标签加载完成，再提取粉丝数。

        进入主页后由于网络延迟，粉丝数可能短暂为空。这里轮询检测
        "粉丝"标签节点出现，再调用父类 _extract_follower_count 提取。
        超时则降级为父类方法直接提取（可能返回 None）。
        """
        import time as _time
        deadline = _time.time() + timeout
        # 阶段1：等待"粉丝"标签出现
        fan_label_appeared = False
        while _time.time() < deadline:
            try:
                # 多探针检测：text="粉丝" 或 text 含"粉丝"
                if self.d(text="粉丝").exists(timeout=0.2) or \
                   self.d.xpath('//*[contains(@text, "粉丝")]').exists:
                    fan_label_appeared = True
                    logger.info("[Mode1] 检测到'粉丝'标签已加载，开始提取粉丝数")
                    break
            except Exception:
                pass
            _time.sleep(0.3)

        if not fan_label_appeared:
            logger.warning(f"[Mode1] 等待 {timeout}s 后'粉丝'标签仍未出现，降级直接提取")

        # 阶段2：调用父类提取（最多重试 2 次，间隔 0.5s）
        for attempt in range(2):
            try:
                count = self._extract_follower_count()
                if count is not None:
                    return count
            except Exception as exc:
                logger.warning(f"[Mode1] 提取粉丝数第 {attempt+1}/2 次异常: {exc}")
            _time.sleep(0.5)

        # 最终降级：返回 None，由调用方按"未知粉丝数"降级处理
        return None

    # ============================================================
    # 模式一专属：多层级返回（私信两次 back，未私信一次 back）
    # ============================================================
    def _m1_return_by_pm_state(self, private_message_sent):
        """根据是否发送过私信执行不同层级的返回。

        链路深度：
            - 发了私信：私信页 → 作者主页 → 视频页（2 次 back）
            - 未发私信：作者主页 → 视频页（1 次 back）
        每次 back 后强制等待 UI 稳定，并检测视频页特征，
        若提前回到视频页则立即停止，避免多按 back 误退到首页推荐流。
        """
        import time as _time
        max_back = 2 if private_message_sent else 1
        logger.info(f"[Mode1] 多层级返回：private_message_sent={private_message_sent}, 计划 back {max_back} 次")

        for attempt in range(max_back):
            # 每次返回前先检测是否已回到视频页（提前到达则停止）
            if self._is_video_page_ready():
                logger.info(f"[Mode1] 已回到视频页，停止继续 back（第 {attempt}/{max_back} 次前检测）")
                return True
            try:
                self.d.press("back")
                logger.info(f"[Mode1] 执行第 {attempt+1}/{max_back} 次 back")
            except Exception as exc:
                logger.warning(f"[Mode1] back 操作异常: {exc}")
                return False
            # 强制等待 UI 稳定（不依赖 human_sleep，避免极速模式过快导致漏判）
            _time.sleep(0.6)
            self.human_sleep('fast', custom_range=(0.4, 0.8))

        # 最终确认是否回到视频页
        if self._is_video_page_ready():
            logger.info("[Mode1] 多层级返回完成，已确认回到视频页")
            return True

        logger.warning(f"[Mode1] {max_back} 次 back 后仍未回到视频页，尝试再补 1 次 back")
        try:
            self.d.press("back")
            _time.sleep(0.6)
            self.human_sleep('fast', custom_range=(0.4, 0.8))
        except Exception:
            pass
        return self._is_video_page_ready()

    def _m1_is_on_author_profile(self):
        """模式一专属：验证当前是否在作者主页。

        通过检测作者主页特有标签（粉丝/获赞/作品/关注/私信）来判断。
        视频页不含这些标签，可有效区分。要求 ≥2 个命中，避免单点误判。
        """
        try:
            ui_xml = self.d.dump_hierarchy(compressed=True) or ""
            if not ui_xml:
                return False
            matched = [m for m in self._M1_PROFILE_MARKERS if m in ui_xml]
            if len(matched) >= 2:
                logger.info(f"[Mode1] 已到达作者主页（命中标签: {matched}）")
                return True
            return False
        except Exception as exc:
            logger.warning(f"[Mode1] 验证作者主页失败: {exc}")
            return False

    def _m1_already_followed(self):
        """模式一专属：检测是否已经关注过该作者。"""
        try:
            for text in self._M1_FOLLOWED_TEXTS:
                if self.d(text=text).exists(timeout=0.3):
                    return True
            return False
        except Exception:
            return False


class Mode1Handler:
    """模式1：作者私信流处理器。

    设计要点：
        1. 代码绝对复用：关注/私信直接调用 FollowAuthorAction，禁止重写。
        2. 严禁评论相关调用：模式1 与评论截流链路完全隔离，
           不触发 OpenCommentSectionAction / PostCommentAction 等评论动作。
        3. 无损回弹机制：关注/私信结束后由 _video_loop 触发 d.swipe()
           下滑切换到下一个视频。
    """

    def __init__(self, task_flow):
        """注入 TikTokTaskFlow 实例，复用其 runner / anti / db / 状态机。"""
        self.tf = task_flow
        # 注意：不缓存 self.d，改为 @property 动态获取，
        # 确保 BaseAction 重连设备后 handler 能立即用到新的 u2_device 实例。
        self.config = task_flow.config
        self.db = task_flow.db
        self.anti = task_flow.anti

    @property
    def d(self):
        """动态获取最新设备实例（重连后自动跟随 task_flow.runner.device）。"""
        return self.tf.runner.device

    # ============================================================
    # 首页流逃逸检测（模式1 专用，不影响其他模式）
    # ============================================================
    def _is_home_feed_strict(self) -> bool:
        """严格检测当前是否在首页推荐流（模式1 专用）。

        判断规则：页面出现"推荐/关注/朋友/商城/直播/经验"中任意一个首页 Tab
        关键词，且没有返回箭头（搜索结果视频页一定有返回箭头），即判定为首页流。

        与 task_runner._is_home_feed_page 的区别：
        - task_runner 版本要求 tabs >= 2（宽松，用于全局状态机恢复）
        - handler 版本要求 tabs >= 1（严格，确保关键词视频流纯净）
        """
        try:
            ui_xml = self.tf._dump_ui()
            if not ui_xml:
                return False
            home_tabs = ("推荐", "关注", "朋友", "商城", "直播", "经验")
            matched_tabs = [tab for tab in home_tabs if tab in ui_xml]
            if not matched_tabs:
                return False
            has_back_arrow = bool(re.search(
                r'content-desc="[^"]*(?:返回|回到搜索|上一页)[^"]*"', ui_xml))
            if has_back_arrow:
                return False
            logger.warning(
                f"模式1 检测到首页流关键词: {matched_tabs}，判定为首页推荐流")
            return True
        except Exception as exc:
            logger.debug(f"模式1 检测首页流失败: {exc}")
            return False

    # ============================================================
    # 模式1 专用：兜底点击第一个视频（修复筛选后无法进入视频页）
    # ============================================================
    def _m1_fallback_click_first_video(self):
        """兜底点击第一个视频，解决筛选"未观看"后无法进入视频页的问题。

        定位策略（按优先级）：
            1. 抓取视频封面元素 Bounds 点击（content-desc 含"视频"或可点击封面节点）
            2. 屏幕中心偏下区域点击（搜索结果第一个视频常见位置：x=0.5, y=0.55~0.62）
               —— 不使用死板的绝对坐标，采用相对屏幕尺寸的比例定位
        所有策略均包裹 try...except，失败返回 False，由调用方走重置流程。
        """
        d = self.d
        try:
            w, h = d.window_size()
        except Exception as exc:
            logger.error(f"[Mode1] 兜底点击首视频：获取屏幕尺寸失败: {exc}")
            return False

        # ===== 策略1：抓取视频封面元素 Bounds 点击 =====
        # 抖音搜索结果页的视频封面多为可点击 ImageView/FrameLayout，
        # 通过 content-desc 含"视频"或大尺寸可点击节点定位
        try:
            # 探针1.1：content-desc 含"视频"的可点击节点
            nodes = d.xpath('//*[contains(@content-desc, "视频") and @clickable="true"]').all()
            # 筛选可见且尺寸较大的节点（封面通常面积大）
            for node in nodes:
                try:
                    info = node.info
                    visible = info.get('visibleToUser', info.get('visible', False))
                    if not visible:
                        continue
                    bounds = info.get('bounds', {}) or {}
                    width = bounds.get('right', 0) - bounds.get('left', 0)
                    height = bounds.get('bottom', 0) - bounds.get('top', 0)
                    # 封面节点尺寸阈值：宽>200px 或 高>200px
                    if width > 200 or height > 200:
                        cx = int((bounds.get('left', 0) + bounds.get('right', 0)) / 2)
                        cy = int((bounds.get('top', 0) + bounds.get('bottom', 0)) / 2)
                        logger.info(f"[Mode1] 兜底点击首视频(封面Bounds): ({cx},{cy}) "
                                    f"size={width}x{height}")
                        self.anti.human_click(d, cx, cy, jitter_range=8)
                        return True
                except Exception:
                    continue
        except Exception as exc:
            logger.debug(f"[Mode1] 兜底点击首视频(策略1)异常: {exc}")

        # ===== 策略2：屏幕中心偏下区域点击（相对坐标，不依赖具体元素） =====
        # 搜索结果页第一个视频封面通常位于屏幕中心偏下（y=0.55~0.62）
        try:
            cx = int(w * 0.50) + random.randint(-20, 20)
            cy = int(h * 0.58) + random.randint(-15, 15)
            logger.info(f"[Mode1] 兜底点击首视频(中心偏下): ({cx},{cy}) "
                        f"screen={w}x{h}")
            self.anti.human_click(d, cx, cy, jitter_range=8)
            self.tf._interruptible_sleep(random.uniform(0.8, 1.5))
            return True
        except Exception as exc:
            logger.warning(f"[Mode1] 兜底点击首视频(策略2)异常: {exc}")

        return False

    # ============================================================
    # 对外主入口
    # ============================================================
    def execute(self, video_id: str, video_title: str,
                video_started_at: float) -> dict:
        """执行模式1 完整链路：关注作者 + 私信作者。

        返回 dict：
            {
                "followed": bool,             # 是否关注成功
                "private_message_sent": bool, # 是否私信发送成功
                "follower_count": str,        # 作者粉丝数（取不到为空串）
                "skipped": bool,              # 是否因限额/概率/功能关闭而跳过
                "skip_reason": str,           # 跳过原因（skipped=True 时填充）
            }
        """
        result = {
            "followed": False,
            "private_message_sent": False,
            "follower_count": "",
            "skipped": False,
            "skip_reason": "",
        }

        # ===== 首页流逃逸检测（严格版，确保在关键词搜索视频流中执行） =====
        if self._is_home_feed_strict():
            logger.warning("模式1 检测到首页推荐流逃逸，重新进入关键词搜索")
            self.db.update_video_detail(video_id, action_event={
                "t": _now_str(), "phase": "B.2", "msg": "首页流逃逸，重新搜索",
            })
            self.tf._reset_and_reenter_video_flow("模式1-首页流逃逸")
            result["skipped"] = True
            result["skip_reason"] = "首页流逃逸"
            return result

        # ===== 视频页就绪确认（重构：筛选后显式等待 + 兜底点击第一个视频） =====
        # 修复点1：筛选"未观看"后页面需要时间刷新，强制等待 2-3s 让搜索结果列表稳定
        # 修复点2：不在视频页时，先尝试点击屏幕中心偏下区域进入第一个视频，
        #         而不是直接走 _reset_and_reenter_video_flow（代价高、会重新搜索+筛选）
        self.tf._check_stop()
        self.tf._interruptible_sleep(random.uniform(2.0, 3.0))

        if not self.tf._recover_to_video_page("Mode1-执行前确认视频页", max_back=2):
            logger.warning("[Mode1] 执行前不在视频页，尝试兜底点击第一个视频区域")
            self.db.update_video_detail(video_id, action_event={
                "t": _now_str(), "phase": "B.2", "msg": "视频页未就绪，兜底点击首视频",
            })
            # 兜底：点击屏幕中心偏下区域（搜索结果第一个视频常见位置）
            if self._m1_fallback_click_first_video():
                self.tf._interruptible_sleep(random.uniform(1.5, 2.5))
                if self.tf._recover_to_video_page("Mode1-兜底点击后确认", max_back=2):
                    logger.info("[Mode1] 兜底点击第一个视频成功，已进入视频页")
                else:
                    logger.warning("[Mode1] 兜底点击后仍未到视频页，重置并重进视频流")
                    if not self.tf._reset_and_reenter_video_flow("Mode1-兜底点击失败"):
                        logger.error("[Mode1] 重置并重进视频流失败，跳过本视频")
                        self.db.update_video_detail(video_id, action_event={
                            "t": _now_str(), "phase": "B.2", "msg": "重进视频流失败",
                        })
                        result["skipped"] = True
                        result["skip_reason"] = "视频页未就绪"
                        return result
            else:
                # 兜底点击失败，走重置流程
                logger.warning("[Mode1] 兜底点击第一个视频失败，重置并重进视频流")
                if not self.tf._reset_and_reenter_video_flow("Mode1-视频页未就绪"):
                    logger.error("[Mode1] 重置并重进视频流失败，跳过本视频")
                    self.db.update_video_detail(video_id, action_event={
                        "t": _now_str(), "phase": "B.2", "msg": "重进视频流失败",
                    })
                    result["skipped"] = True
                    result["skip_reason"] = "视频页未就绪"
                    return result

        # ===== 步骤0：单视频硬超时熔断 =====
        if self.tf._video_processing_timed_out(video_started_at):
            logger.warning("视频处理超时，跳过作者私信流")
            self.db.update_video_detail(video_id, action_event={
                "t": _now_str(), "phase": "B.2", "msg": "跳过(超时)",
            })
            result["skipped"] = True
            result["skip_reason"] = "超时"
            return result

        # ===== 步骤1：功能开关校验 =====
        # 当 business_mode=1 显式设置时，隐含启用作者关注/私信，
        # 不依赖 enable_author_follow 独立开关
        business_mode = self.config.get('interaction', {}).get('business_mode')
        if not self.tf._interaction_enabled("enable_author_follow"):
            if business_mode == 1:
                logger.warning("business_mode=1 隐含启用作者关注/私信，"
                               "忽略 enable_author_follow=false")
            else:
                logger.info("已关闭功能: 作者主页/关注/私信，跳过")
                self.db.update_video_detail(video_id, action_event={
                    "t": _now_str(), "phase": "B.2",
                    "msg": "功能关闭:关注/私信",
                })
                result["skipped"] = True
                result["skip_reason"] = "功能关闭"
                return result

        # ===== 步骤2：限额 / 概率决策 =====
        self.tf._check_stop()
        if not self.anti.can_do('follow') or not self.tf._probability_allows('follow'):
            logger.info("限额/概率决策: 跳过关注/私信")
            self.db.update_video_detail(video_id, action_event={
                "t": _now_str(), "phase": "B.2",
                "msg": "跳过关注/私信(限额/概率)",
            })
            self.tf._interruptible_sleep(random.uniform(1.0, 2.5))
            result["skipped"] = True
            result["skip_reason"] = "限额/概率"
            return result

        # ===== 步骤3：私信开关与限额决策 =====
        private_message_allowed = (
            self.tf._interaction_enabled("enable_private_message", False)
            and self.anti.can_do('private_message')
            and self.tf._probability_allows('private_message')
        )

        # ===== 步骤5：右滑进入作者主页（FollowAuthorAction 内部横滑） =====
        # ===== 步骤6：判断粉丝数是否私信（FollowAuthorAction 内部取粉丝数+阈值判断） =====
        # 上述两步合并由 FollowAuthorAction 完成：横滑进主页 → 取粉丝数 →
        # 根据粉丝数阈值判断是否关注 → 根据阈值判断是否私信 → 返回视频页。
        # 关注是私信的隐含前提（抖音陌生人私信需先关注），故保留。
        self.tf._report(current_action="步骤5: 右滑进入作者主页")
        logger.info("【模式1·步骤5】右滑进入作者主页")
        stable, follow_result = self.tf._run_feature_safely(
            "作者主页/关注/私信",
            lambda: self.tf.runner.run_action(
                Mode1AuthorAction,
                private_message_allowed=private_message_allowed,
            ),
        )

        # ===== 步骤6结果解析：判断粉丝数是否私信的执行结果 =====
        if isinstance(follow_result, dict):
            follower_count = follow_result.get("follower_count") or ""
            if follower_count:
                logger.info(f"【模式1·步骤6】作者粉丝数={follower_count}，"
                            f"私信决策={'允许' if private_message_allowed else '禁止'}")
                self.db.update_video_detail(
                    video_id, follower_count=str(follower_count),
                )
                result["follower_count"] = str(follower_count)
            if follow_result.get("followed"):
                self.db.update_interaction(video_id, "follow")
                self.tf._report(executed_action="关注作者")
                self.db.update_video_detail(video_id, action_event={
                    "t": _now_str(), "phase": "B.2", "msg": "关注成功",
                })
                result["followed"] = True
            if follow_result.get("private_message_sent"):
                self.db.update_interaction(video_id, "private_message")
                self.tf._report(executed_action="步骤6: 私信发送成功")
                logger.info("【模式1·步骤6】已根据粉丝数阈值发送私信")
                self.db.update_video_detail(
                    video_id, pm_sent=1,
                    action_event={
                        "t": _now_str(), "phase": "B.2",
                        "msg": "私信发送成功",
                    },
                )
                result["private_message_sent"] = True
        elif follow_result:
            # 旧版返回 bool True：仅关注成功，无私信
            self.db.update_interaction(video_id, "follow")
            self.tf._report(executed_action="关注作者")
            self.db.update_video_detail(video_id, action_event={
                "t": _now_str(), "phase": "B.2", "msg": "关注成功(无私信)",
            })
            result["followed"] = True

        if not stable:
            self.db.update_video_detail(video_id, action_event={
                "t": _now_str(), "phase": "B.2",
                "msg": "关注/私信失败(页面不稳定)",
            })

        self.tf._interruptible_sleep(random.uniform(1.0, 2.5))
        return result
