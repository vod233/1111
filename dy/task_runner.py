import time
import re
import random
import logging
import datetime
import os
import yaml

from .main_controller import ScoutTaskRunner
from .actions.navigation import (
    EnterSearchAction, ApplyFiltersAction,
    EnterFirstVideoAction, SwipeNextVideoAction, ResetToSearchAction
)
from .actions.interaction import (
    DoubleClickLikeAction, GetCurrentVideoLinkAction
)
from .actions.locators import TikTokLocators as L
from .zhineng_reply_agent import DYReplyAgent
from .db_manager import DBManager
from .anti_detection import AntiDetectionEngine, BehaviorRandomizer, HumanSleep
# 模式1：作者私信流（独立文件夹存放，复用模式2 上游链路）
from mode1 import Mode1Handler
# 模式2：评论区截流（独立文件夹存放，复用 dy.* 上游链路）
from mode2 import Mode2Handler
# 模式3：自定义评论截流（独立文件夹存放，复用模式2 上游链路）
from mode3 import Mode3Handler
# 模式4：搜索→视频→作者主页→粉丝数判断→私信（模式三前半 + 模式一后半）
from mode4 import Mode4Handler
# 模式5：智能深度挖掘客户（智能评论 + 智能意向识别 + 楼中楼回复 + 同步私信）
from mode5 import Mode5Handler

logger = logging.getLogger(__name__)


def _now_str():
    """当前时间字符串，用于 action_event 时间戳"""
    return datetime.datetime.now().strftime("%H:%M:%S")

class TikTokTaskFlow:
    """
    具体的业务任务流
    将原子动作串联起来，形成如"搜索 -> 筛选 -> 刷视频 -> 互动"的完整逻辑
    """
    def __init__(self, serial=None, config_path=None, status_reporter=None):
        self.runner = ScoutTaskRunner(serial=serial, config_path=config_path)
        self.config = self.runner.config
        # 保存配置文件路径，供 start() 时重新读取最新配置（解决前端保存后任务仍用旧关键词的问题）
        self.config_path = config_path
        self.db = DBManager()
        self.reply_agent = DYReplyAgent(self.config)

        # 初始化防风控引擎
        self.anti = AntiDetectionEngine(config=self.config, db_manager=self.db)

        # 状态记录，用于防重防卡死
        self.last_share_token = None
        self.last_description = None
        self.current_keyword = None
        # 视频计数器（用于前端详情展示第几个关键词的第几个视频）
        self.keyword_index = 0
        self.video_index = 0

        # 停止标识
        self.is_stopped = False
        self.is_paused = False
        # 日上限信号：True 表示已触达日上限，需挂起等待次日 0:00 自动恢复
        self._daily_limit_reached = False

        # 状态上报回调：由后端注入，用于首页手机框动态展示
        # 签名：reporter(current_action=None, executed_action=None)
        self.status_reporter = status_reporter

    def _report(self, current_action=None, executed_action=None):
        """向首页上报当前动作与已执行动作；失败不影响任务流。"""
        try:
            if self.status_reporter:
                self.status_reporter(current_action=current_action, executed_action=executed_action)
        except Exception as exc:
            logger.debug(f"上报动作状态失败: {exc}")

    def _interaction_enabled(self, key, default=True):
        return bool(self.config.get('interaction', {}).get(key, default))

    def _probability_decision_enabled(self):
        """是否启用概率决策（防风控）。关闭时每个视频都执行所有已开启功能。"""
        return bool(self.config.get('anti_detection', {}).get('interaction_probability', {}).get('enabled', False))

    def _probability_allows(self, action_type):
        """概率决策门控：开关关闭时总是 True（每个视频都执行）；开启时按概率。"""
        if not self._probability_decision_enabled():
            return True
        return self.anti.should_interact(action_type)

    def stop(self):
        """通知任务流结束执行"""
        self.is_stopped = True
        logger.info("收到结束指令，准备退出任务流...")

    def pause(self):
        """通知任务流暂停"""
        self.is_paused = True
        logger.info("收到暂停指令，任务挂起...")

    def resume(self):
        """通知任务流继续"""
        self.is_paused = False
        logger.info("收到继续指令，任务恢复执行...")

    def _interruptible_sleep(self, seconds):
        """可被暂停和停止打断的休眠"""
        slept = 0
        while slept < seconds:
            self._check_stop()
            time.sleep(0.5)
            slept += 0.5

    def _check_stop(self):
        """检查是否收到了结束或暂停指令"""
        # 如果处于暂停状态，就在这里循环等待，直到取消暂停或直接结束
        while self.is_paused:
            if self.is_stopped:
                break
            time.sleep(1)

        if self.is_stopped:
            logger.info("检测到结束指令，中断当前执行！")
            raise InterruptedError("用户手动结束了任务")

    def _dismiss_video_context_menu_if_present(self):
        """关闭抖音视频长按菜单，避免误触后后续动作点在菜单上。"""
        menu_markers = ("不感兴趣", "倍速", "清屏播放", "识别图片", "添加至稍后再看")
        try:
            ui_xml = self._dump_ui()
            has_menu = any(marker in ui_xml for marker in menu_markers) if ui_xml else any(
                self.runner.device(text=marker).exists(timeout=0.4) for marker in menu_markers
            )
            if has_menu:
                logger.warning("检测到抖音视频长按菜单，执行返回关闭")
                width, height = self.runner.device.window_size()
                try:
                    self.anti.human_click(self.runner.device, int(width * 0.5), int(height * 0.12), jitter_range=4)
                    self._interruptible_sleep(0.4)
                except Exception:
                    pass
                ui_xml_after = self._dump_ui()
                if any(marker in ui_xml_after for marker in menu_markers):
                    self.runner.device.press("back")
                    self._interruptible_sleep(0.5)
                return True
        except Exception as e:
            logger.debug(f"检测/关闭视频长按菜单失败: {e}")
        return False

    def _selected_feature_chain_enabled(self):
        """当前是否启用了会连续改变页面状态的功能链路。
        业务模式 1/2/3/4/5 均涉及页面跳转（作者主页/评论区/私信），必须屏蔽随机首页浏览行为。
        """
        business_mode = self.config.get('interaction', {}).get('business_mode')
        if business_mode in (1, 2, 3, 4, 5):
            return True
        keys = (
            "enable_author_follow",
            "enable_video_comment",
            "enable_comment_lead",
            "enable_comment_lead_pm",
            "enable_private_message",
        )
        return any(self._interaction_enabled(key, False) for key in keys)

    def _xpath_exists(self, xpath, timeout=0.1):
        try:
            return self.runner.device.xpath(xpath).exists(timeout=timeout)
        except TypeError:
            try:
                return bool(self.runner.device.xpath(xpath).exists)
            except Exception:
                return False
        except Exception:
            return False

    def _resource_exists(self, resource_id, timeout=0.1):
        try:
            return self.runner.device(resourceId=resource_id).exists(timeout=timeout)
        except TypeError:
            try:
                return bool(self.runner.device(resourceId=resource_id).exists)
            except Exception:
                return False
        except Exception:
            return False

    def _dump_ui(self):
        try:
            return self.runner.device.dump_hierarchy(compressed=True) or ""
        except Exception as exc:
            logger.debug(f"dump UI 失败: {exc}")
            return ""

    def _is_video_page_ready(self, ui_xml=None):
        """确认当前是抖音全屏视频页，避免在其他页面继续坐标点击。"""
        try:
            if ui_xml is None:
                ui_xml = self._dump_ui()
            if ui_xml:
                features = {
                    "share": bool(re.search(r'content-desc="[^"]*分享[^"]*按钮[^"]*"', ui_xml)),
                    "comment": bool(re.search(r'content-desc="[^"]*评论[^"]*按钮[^"]*"', ui_xml)),
                    "bottom_nav": all(label in ui_xml for label in ("首页", "消息", "我")),
                    "video_container": "视频" in ui_xml,
                }
                score = sum(1 for present in features.values() if present)
                logger.debug(f"视频页特征: {features}, score={score}")
                return score >= 3

            features = {
                "share": self._xpath_exists(L.SHARE_BTN_DYNAMIC, timeout=0.5),
                "comment": self._xpath_exists(L.COMMENT_BTN_DYNAMIC, timeout=0.5),
                "bottom_nav": any(
                    self.runner.device(descriptionContains=label).exists(timeout=0.2)
                    for label in ("首页", "朋友", "消息", "我")
                ),
                "video_container": self.runner.device(description="视频").exists(timeout=0.2),
            }
            score = sum(1 for present in features.values() if present)
            logger.debug(f"视频页特征: {features}, score={score}")
            return score >= 3
        except Exception as exc:
            logger.debug(f"识别视频页失败: {exc}")
        return False

    def _is_home_feed_page(self, ui_xml=None):
        """检测当前是否在首页推荐流（而非搜索结果视频流）。
        区分特征：
        - 首页推荐页顶部出现"推荐"/"关注"/"朋友"/"商城"/"直播"等首页专属Tab标签
        - 搜索结果视频页顶部有返回箭头或搜索上下文
        - 首页推荐页全屏视频不显示返回箭头

        加固2：tabs 阈值从 ≥2 收紧到 ≥1，统一严格规则。
        原因：部分抖音版本首页只显示单个 Tab（如"推荐"），或 Tab 文字被截断，
        ≥2 会漏判；≥1 + 返回箭头判断已足够区分搜索视频流（搜索结果视频页必有返回箭头）。
        """
        try:
            if ui_xml is None:
                ui_xml = self._dump_ui()
            if not ui_xml:
                return False
            home_tabs = ("推荐", "关注", "朋友", "商城", "直播", "经验")
            matched_tabs = [tab for tab in home_tabs if tab in ui_xml]
            has_home_tabs = len(matched_tabs) >= 1
            has_back_arrow = bool(re.search(r'content-desc="[^"]*(?:返回|回到搜索|上一页)[^"]*"', ui_xml))
            has_search_context = bool(re.search(r'content-desc="[^"]*搜索[^"]*"', ui_xml))
            has_live_entry = "LIVE" in ui_xml or "直播" in ui_xml
            is_home = has_home_tabs and not has_back_arrow and not has_search_context
            if is_home:
                logger.warning(
                    f"检测到首页推荐流: matched_tabs={matched_tabs}, back_arrow={has_back_arrow}, "
                    f"search_ctx={has_search_context}, live={has_live_entry}"
                )
            return is_home
        except Exception as exc:
            logger.debug(f"检测首页推荐流失败: {exc}")
            return False

    def _detect_page_state(self):
        """返回当前页面的粗粒度状态，用于动作前后日志和恢复决策。"""
        device = self.runner.device
        try:
            ui_xml = self._dump_ui()
            if ui_xml:
                if any(marker in ui_xml for marker in ("不感兴趣", "倍速", "清屏播放", "识别图片", "添加至稍后再看")):
                    return "context_menu"

                if L.SHARE_PANEL_CONTAINER in ui_xml or "复制链接" in ui_xml or "分享链接" in ui_xml:
                    return "share_panel"

                if L.COMMENT_LIST_CONTAINER in ui_xml or L.COMMENT_CARD_CONTAINER_ID in ui_xml or "暂时没有更多了" in ui_xml:
                    return "comment_panel"

                if re.search(r'class="android\.widget\.EditText"[^>]*focused="true"', ui_xml):
                    return "input_or_chat"
                # FIX-03: 键盘已弹出但 EditText 失焦时，focused=true 检测会漏判。
                # 增加可见 EditText 兜底检测，避免误判为 video_page 导致键盘残留。
                if re.search(r'class="android\.widget\.EditText"[^>]*visible="true"', ui_xml):
                    return "input_or_chat"

                if any(marker in ui_xml for marker in ("分享名片", "发私信", "设置备注", "特别关注", "取消关注", "不让他(她)看")):
                    return "profile_sheet"

                if self._is_video_page_ready(ui_xml):
                    return "video_page"

                if any(marker in ui_xml for marker in ("粉丝", "获赞", "作品")):
                    return "profile_page"

                if "首页" in ui_xml or "搜索" in ui_xml:
                    return "home_or_search"

            menu_markers = ("不感兴趣", "倍速", "清屏播放", "识别图片", "添加至稍后再看")
            if any(device(text=marker).exists(timeout=0.3) for marker in menu_markers):
                return "context_menu"

            if self._resource_exists(L.SHARE_PANEL_CONTAINER) or self._xpath_exists(L.COPY_LINK_BTN):
                return "share_panel"

            if self._resource_exists(L.COMMENT_LIST_CONTAINER) or self._resource_exists(L.COMMENT_CARD_CONTAINER_ID) or self._xpath_exists(L.COMMENT_NO_MORE_TEXT):
                return "comment_panel"

            if self._xpath_exists(L.COMMENT_EDIT_TEXT_XPATH):
                return "input_or_chat"

            profile_sheet_markers = ("分享名片", "发私信", "设置备注", "特别关注", "取消关注", "不让他(她)看")
            if any(device(text=marker).exists(timeout=0.2) for marker in profile_sheet_markers):
                return "profile_sheet"

            if self._is_video_page_ready():
                return "video_page"

            profile_markers = ("粉丝", "获赞", "作品", "关注")
            if any(device(text=marker).exists(timeout=0.1) for marker in profile_markers):
                return "profile_page"

            if device(text=L.HOME_TAB_TEXT).exists(timeout=0.1) or self._xpath_exists(L.SEARCH_BTN_DESC):
                return "home_or_search"
        except Exception as exc:
            logger.debug(f"检测页面状态失败: {exc}")
        return "unknown"

    def _recover_to_video_page(self, reason, max_back=5):
        """
        受控恢复到全屏视频页。
        不做盲目连续返回；每次 back 后都重新确认状态。
        返回 True 表示已在视频页（且不在首页推荐流）；False 表示恢复失败。
        """
        for attempt in range(max_back + 1):
            self._check_stop()
            state = self._detect_page_state()
            logger.info(f"状态检查[{reason}] 第 {attempt + 1}/{max_back + 1} 次: {state}")
            if state == "video_page":
                if self._is_home_feed_page():
                    logger.warning(f"[{reason}] 当前虽在视频页，但检测到首页推荐流（非搜索结果流），需重置回搜索")
                    return False
                return True

            if attempt >= max_back:
                logger.warning(f"恢复视频页失败[{reason}]，最终状态: {state}")
                return False

            logger.info(f"尝试关闭/返回当前状态[{state}] -> 视频页")
            try:
                if state == "context_menu":
                    self._dismiss_video_context_menu_if_present()
                else:
                    self.runner.device.press("back")
            except Exception as exc:
                logger.warning(f"执行返回键失败[{reason}]: {exc}")
                return False
            self._interruptible_sleep(0.8)

        return False

    def _run_feature_safely(self, feature_name, callback):
        """
        为执行功能选择中的每个动作建立硬边界。
        动作前必须在视频页，动作后必须恢复到视频页。
        """
        before_state = self._detect_page_state()
        logger.info(f"功能前状态[{feature_name}]: {before_state}")
        if not self._recover_to_video_page(f"{feature_name}-执行前"):
            logger.warning(f"跳过功能[{feature_name}]：执行前无法确认视频页")
            return False, None

        result = None
        try:
            result = callback()
            self._dismiss_video_context_menu_if_present()
        except InterruptedError:
            raise
        except Exception as exc:
            logger.error(f"功能[{feature_name}]执行异常: {exc}")
            result = None

        after_state = self._detect_page_state()
        logger.info(f"功能后状态[{feature_name}]: {after_state}")
        recovered = self._recover_to_video_page(f"{feature_name}-执行后")
        if not recovered:
            logger.warning(f"功能[{feature_name}]后恢复失败，跳过当前视频剩余功能")
            return False, result
        return True, result

    def _resolve_business_mode(self):
        """解析业务模式：1=作者私信流，2=评论区截流，3=自定义评论截流，
        4=搜索→视频→作者主页→粉丝数判断→私信（模式三前半+模式一后半），
        5=智能深度挖掘客户（智能评论+智能意向识别+楼中楼回复+同步私信）。
        缺省时由现有 enable_* 开关自动推断（向后兼容）。
        """
        interaction = self.config.get('interaction', {})
        mode = interaction.get('business_mode')
        if mode in (1, 2, 3, 4, 5):
            logger.info(f"业务模式由 business_mode={mode} 指定")
            return mode
        # 自动推断
        if self._interaction_enabled("enable_author_follow") or self._interaction_enabled("enable_private_message"):
            logger.info("业务模式自动推断为 1（作者私信流）")
            return 1
        if self._interaction_enabled("enable_video_comment") or self._interaction_enabled("enable_comment_lead"):
            logger.info("业务模式自动推断为 2（评论区截流）")
            return 2
        logger.info("未启用任何互动链路，仅执行全局点赞")
        return 0

    def _global_pre_action_like(self, video_id, video_started_at):
        """全局前置点赞（受 enable_like 开关 + 限额/概率控制）。"""
        if not self._interaction_enabled("enable_like"):
            logger.info("已关闭功能: 点赞，跳过")
            self.db.update_video_detail(video_id, action_event={"t": _now_str(), "phase": "B.1", "msg": "功能关闭:点赞"})
            return
        self._check_stop()
        if not self.anti.can_do('like') or not self._probability_allows('like'):
            logger.info("限额/概率决策: 跳过点赞")
            self.db.update_video_detail(video_id, action_event={"t": _now_str(), "phase": "B.1", "msg": "跳过点赞(限额/概率)"})
            self._interruptible_sleep(random.uniform(0.8, 2.0))
            return
        self._report(current_action="执行 智能 智能算法加权互动")
        stable, liked = self._run_feature_safely(
            "点赞",
            lambda: self.runner.run_action(DoubleClickLikeAction),
        )
        if liked:
            self.db.update_interaction(video_id, "like")
            self._report(executed_action="点赞")
            self.db.update_video_detail(video_id, action_event={"t": _now_str(), "phase": "B.1", "msg": "点赞成功"})
        if not stable:
            self.db.update_video_detail(video_id, action_event={"t": _now_str(), "phase": "B.1", "msg": "点赞失败(页面不稳定)"})
        elif not liked:
            logger.info("点赞未成功但页面稳定，继续执行后续功能")
            self.db.update_video_detail(video_id, action_event={"t": _now_str(), "phase": "B.1", "msg": "点赞未成功(页面稳定,不阻断)"})
        self._interruptible_sleep(random.uniform(0.8, 2.0))

    def _pipeline_author_dm(self, video_id, video_title, video_started_at):
        """模式1：作者私信流 — 关注作者 + 私信。严禁评论相关调用。

        完整链路委托给 Mode1Handler.execute：
            1. 单视频硬超时熔断
            2. 功能开关校验（business_mode=1 隐式启用，忽略 enable_author_follow=false）
            3. 限额 / 概率决策
            4. 私信开关与限额决策
            5. 执行关注 + 私信（复用 FollowAuthorAction，由 _run_feature_safely 包裹）
            6. 解析执行结果并落库
        返回后由 _video_loop 触发 SwipeNextVideoAction 完成下滑切换。
        """
        # 显式启用模式1：business_mode=1 时隐含启用作者关注/私信
        business_mode = self.config.get('interaction', {}).get('business_mode')
        if business_mode == 1:
            logger.info("business_mode=1 隐含启用作者关注/私信链路")

        # 委托给 Mode1Handler 执行完整链路
        handler = Mode1Handler(task_flow=self)
        try:
            result = handler.execute(
                video_id=video_id,
                video_title=video_title,
                video_started_at=video_started_at,
            )
        except InterruptedError:
            raise
        except Exception as exc:
            logger.error(f"模式1 执行异常: {exc}")
            result = {
                "followed": False,
                "private_message_sent": False,
                "follower_count": "",
                "skipped": False,
                "skip_reason": f"异常: {exc}",
            }

        # 记录执行结果到 DB（汇总日志）
        followed = bool(result.get("followed", False))
        pm_sent = bool(result.get("private_message_sent", False))
        if followed or pm_sent:
            logger.info(f"模式1 汇总：关注={'成功' if followed else '未成功'}"
                        f"，私信={'成功' if pm_sent else '未发送'}"
                        f"{('，粉丝数=' + result.get('follower_count', '')) if result.get('follower_count') else ''}")
        elif result.get("skipped"):
            logger.info(f"模式1 跳过：{result.get('skip_reason', '未知原因')}")

    def _pipeline_comment_ecosystem(self, video_id, video_title, video_started_at):
        """模式2：评论区截流 — 一次展开评论面板，闭环完成发主评+截流+私信，最后统一关闭。

        完整链路委托给 Mode2Handler.execute：
            1. 单视频硬超时熔断
            2. 功能开关校验（business_mode=2 隐式启用评论 + 截流）
            3. 智能 评论生成 + B.4/B.5 策略决策
            4. 一次打开评论区
            5. [动作1] 发 智能 主评论（PostCommentAction）
            6. [动作2] 截流 + 楼中楼私信（ProcessCommentSectionAction + CommentLeadPmAction）
            7. 统一关闭评论区，无损回弹至视频页
        返回后由 _video_loop 触发 SwipeNextVideoAction 完成下滑切换。
        """
        # 显式启用模式2：business_mode=2 时隐含启用视频评论 + 评论区截流
        business_mode = self.config.get('interaction', {}).get('business_mode')
        if business_mode == 2:
            logger.info("business_mode=2 隐含启用评论区截流链路")

        # 委托给 Mode2Handler 执行完整链路
        handler = Mode2Handler(task_flow=self)
        try:
            result = handler.execute(
                video_id=video_id,
                video_title=video_title,
                video_started_at=video_started_at,
            )
        except InterruptedError:
            raise
        except Exception as exc:
            logger.error(f"模式2 执行异常: {exc}")
            result = {
                "comment_sent": False,
                "lead_reply_sent": False,
                "lead_pm_sent": False,
                "lead_pm_reason": f"异常: {exc}",
                "recovered": False,
                "skipped": False,
                "skip_reason": f"异常: {exc}",
            }

        # 记录执行结果到 DB（汇总日志）
        comment_sent = bool(result.get("comment_sent", False))
        lead_reply = bool(result.get("lead_reply_sent", False))
        lead_pm = bool(result.get("lead_pm_sent", False))
        if comment_sent or lead_reply or lead_pm:
            logger.info(f"模式2 汇总：主评={'成功' if comment_sent else '未发送'}"
                        f"，楼中楼回复={'成功' if lead_reply else '未发送'}"
                        f"，楼中楼私信={'成功' if lead_pm else '未发送'}")
        elif result.get("skipped"):
            logger.info(f"模式2 跳过：{result.get('skip_reason', '未知原因')}")

    def _pipeline_mode5_zhineng_mining(self, video_id, video_title, video_started_at):
        """模式5：智能深度挖掘客户 — 智能评论 + 智能意向识别 + 楼中楼回复 + 同步私信。

        完整链路委托给 Mode5Handler.execute：
            1. 复用 OpenCommentSectionAction 打开评论区（模式2/3 成熟链路）
            2. 智能生成并发送主评论（reply_agent.generate_reply）
            3. 滚动审查大循环（智能意向识别 + 双天花板控制）
            4. 识别到意向客户 → 楼中楼智能回复 + 同步发送私信
            5. 关闭评论区面板（无损回弹至视频页）
        返回后由 _video_loop 触发 SwipeNextVideoAction 完成下滑切换。
        """
        # 显式启用模式5：business_mode=5 时隐含启用智能深度挖掘链路
        business_mode = self.config.get('interaction', {}).get('business_mode')
        if business_mode == 5:
            logger.info("business_mode=5 隐含启用智能深度挖掘客户链路")

        # 执行前必须确认在视频页
        self._check_stop()
        if not self._recover_to_video_page("模式5-执行前"):
            logger.warning("模式5 执行前无法确认视频页，跳过")
            self.db.update_video_detail(video_id, action_event={
                "t": _now_str(), "phase": "M5.0", "msg": "跳过(不在视频页)"
            })
            return

        # 委托给 Mode5Handler 执行完整链路
        handler = Mode5Handler(task_flow=self)
        try:
            result = handler.execute(
                video_id=video_id,
                video_title=video_title,
                video_started_at=video_started_at,
            )
        except InterruptedError:
            raise
        except Exception as exc:
            logger.error(f"模式5 执行异常: {exc}")
            result = {
                "main_comment_sent": False,
                "floor_reply_sent": 0,
                "pm_sent": 0,
                "intent_users": 0,
                "scanned_count": 0,
                "recovered": False,
            }

        # 记录执行结果到 DB（汇总日志）
        floor_count = int(result.get("floor_reply_sent", 0))
        pm_count = int(result.get("pm_sent", 0))
        intent_count = int(result.get("intent_users", 0))
        scanned = int(result.get("scanned_count", 0))
        main_sent = bool(result.get("main_comment_sent", False))
        if floor_count > 0 or pm_count > 0 or main_sent:
            logger.info(f"模式5 汇总：主评={'成功' if main_sent else '失败'}"
                        f"，意向识别 [{scanned}]，命中意向 ×{intent_count}"
                        f"，楼中楼回复 ×{floor_count}，私信 ×{pm_count}")

    def _recover_after_pipeline(self, mode, reason):
        """按模式语义恢复页面状态。失败则重置并重进视频流。"""
        mode_label = {1: "作者私信流", 2: "评论区截流",
                      3: "自定义评论截流",
                      4: "搜索→作者主页→私信",
                      5: "智能深度挖掘客户"}.get(mode, f"模式{mode}")
        logger.info(f"恢复页面[{mode_label}]：{reason}")
        recovered = self._recover_to_video_page(f"{mode_label}-{reason}", max_back=5)
        if not recovered:
            logger.warning(f"{mode_label} 恢复失败，重置并重进视频流")
            self._reset_and_reenter_video_flow(f"{mode_label}-恢复失败")
        return recovered

    def _pipeline_mode3_custom_comment(self, video_id, video_title, video_started_at):
        """模式3：自定义评论截流 — 复用模式2 上游链路 + 自定义主评论 +
        意向客户识别 + 自定义楼中楼回复。

        完整链路委托给 Mode3Handler.execute：
            1. 复用 OpenCommentSectionAction 打开评论区（模式2 成熟链路）
            2. 随机抽取一条自定义主评论发送
            3. 滚动审查大循环（关键词命中 + processed_user_ids 去重 + max_intent_count 熔断）
            4. 关闭评论区面板（无损回弹至视频页）
        返回后由 _video_loop 触发 SwipeNextVideoAction 完成下滑切换，
        重置模式三的单片状态（handler 内部已重置 processed_user_ids）。
        """
        if self._video_processing_timed_out(video_started_at):
            logger.warning("视频处理超时，跳过模式3 自定义评论截流")
            self.db.update_video_detail(video_id, action_event={
                "t": _now_str(), "phase": "M3.0", "msg": "跳过(超时)"
            })
            return

        # 显式启用模式3：business_mode=3 时隐含启用视频评论 + 评论区截流
        business_mode = self.config.get('interaction', {}).get('business_mode')
        if business_mode == 3:
            logger.info("business_mode=3 隐含启用自定义评论截流链路")

        # 执行前必须确认在视频页
        self._check_stop()
        if not self._recover_to_video_page("模式3-执行前"):
            logger.warning("模式3 执行前无法确认视频页，跳过")
            self.db.update_video_detail(video_id, action_event={
                "t": _now_str(), "phase": "M3.0", "msg": "跳过(不在视频页)"
            })
            return

        # 委托给 Mode3Handler 执行完整链路
        handler = Mode3Handler(task_flow=self)
        try:
            result = handler.execute(
                video_id=video_id,
                video_title=video_title,
                video_started_at=video_started_at,
            )
        except InterruptedError:
            raise
        except Exception as exc:
            logger.error(f"模式3 执行异常: {exc}")
            result = {
                "main_comment_sent": False,
                "floor_reply_sent": 0,
                "intent_users": 0,
                "recovered": False,
            }

        # 记录执行结果到 DB（汇总）
        floor_count = int(result.get("floor_reply_sent", 0))
        intent_count = int(result.get("intent_users", 0))
        main_sent = bool(result.get("main_comment_sent", False))
        if floor_count > 0:
            # 楼中楼回复已逐条 update_interaction('comment')，此处仅做汇总日志
            logger.info(f"模式3 汇总：主评={'成功' if main_sent else '失败'}"
                        f"，楼中楼回复 ×{floor_count}，意向客户 ×{intent_count}")

    def _pipeline_mode4_author_dm(self, video_id, video_title, video_started_at):
        """模式4：搜索→视频→作者主页→粉丝数判断→私信（模式三前半 + 模式一后半）。

        阶段一（参考模式三前半部分）：搜索关键词 → 应用筛选 → 进入第一个视频
        该段由 _video_loop 复用模式三上游链路完成，本方法接管视频就绪后的逻辑。

        阶段二（借鉴模式一后半部分）：右滑进作者主页 → 取粉丝数 → 按私信粉丝数
        阈值判断 → 私信/跳过 → 返回视频页。完整链路委托给 Mode4Handler.execute：
            1. 首页流逃逸检测（严格版）
            2. 视频页就绪确认
            3. 单视频硬超时熔断
            4. 功能开关校验（business_mode=4 隐式启用）
            5. 限额 / 概率决策
            6. 临时注入 mode4_pm_followers_threshold 阈值
            7. 执行关注 + 私信（复用 FollowAuthorAction，由 _run_feature_safely 包裹）
            8. 解析执行结果并落库
        返回后由 _video_loop 触发 SwipeNextVideoAction 完成下滑切换。
        """
        # 显式启用模式4：business_mode=4 时隐含启用作者关注/私信
        business_mode = self.config.get('interaction', {}).get('business_mode')
        if business_mode == 4:
            logger.info("business_mode=4 隐含启用模式4 链路（模式三前半+模式一后半）")

        # 委托给 Mode4Handler 执行完整链路
        handler = Mode4Handler(task_flow=self)
        try:
            result = handler.execute(
                video_id=video_id,
                video_title=video_title,
                video_started_at=video_started_at,
            )
        except InterruptedError:
            raise
        except Exception as exc:
            logger.error(f"模式4 执行异常: {exc}")
            result = {
                "followed": False,
                "private_message_sent": False,
                "follower_count": "",
                "skipped": False,
                "skip_reason": f"异常: {exc}",
            }

        # 记录执行结果到 DB（汇总日志）
        followed = bool(result.get("followed", False))
        pm_sent = bool(result.get("private_message_sent", False))
        if followed or pm_sent:
            logger.info(f"模式4 汇总：关注={'成功' if followed else '未成功'}"
                        f"，私信={'成功' if pm_sent else '未发送'}"
                        f"{('，粉丝数=' + result.get('follower_count', '')) if result.get('follower_count') else ''}")
        elif result.get("skipped"):
            logger.info(f"模式4 跳过：{result.get('skip_reason', '未知原因')}")

    def start(self):
        """开始执行完整的采集与互动任务"""
        logger.info("=== 任务流开始 ===")
        self._report(current_action="正在加载 智能 自动化运营引擎...", executed_action="启动任务")

        # 夜间静默时段检查
        self.anti.check_night_mode(check_callback=self._check_stop)

        # 打印当前已有的统计数据
        stats = self.db.get_daily_stats()
        logger.info(f"📊 今日已处理视频: {stats['videos']} 个 | 点赞: {stats['likes']} 次 | 评论: {stats['comments']} 次 | 关注: {stats['follows']} 人")

        # 检查每日全局上限
        max_daily_videos = self.config.get('crawler', {}).get('max_daily_videos', 100)
        if stats['videos'] >= max_daily_videos:
            logger.info(f"🛑 今日处理视频总数({stats['videos']})已达到最高上限({max_daily_videos})，进入次日恢复等待")
            self._daily_limit_reached = True

        # 检查每日互动限额
        if self.anti.daily_limit.check_all_limits():
            logger.info("🛑 今日所有互动类型均已达到上限，进入次日恢复等待")
            self._daily_limit_reached = True

        self._check_stop()
        # 1. 确保抖音处于可用状态
        self.runner.launch_app()
        self._report(current_action="正在配置 智能 专属全域云环境...", executed_action="拉起抖音")

        # 清理设备痕迹
        if self.config.get('anti_detection', {}).get('device_cleanup', {}).get('enabled', True):
            try:
                self.anti.cleanup_device(self.runner.device)
                logger.info("🧹 已清理设备自动化痕迹")
            except Exception as e:
                logger.warning(f"清理设备痕迹失败: {e}")

        # 外层无限循环：跑完一轮关键词后立即开始下一轮，达到日上限则挂起等待次日 0:00 自动恢复
        round_num = 0
        try:
            while True:
                self._check_stop()

                # 日上限信号触发：挂起等待次日 0:00 自动恢复
                if self._daily_limit_reached:
                    self._wait_until_next_day()
                    self._daily_limit_reached = False
                    # 次日恢复后重新检查夜间模式（0:00 后可能仍在夜间静默时段）
                    self.anti.check_night_mode(check_callback=self._check_stop)
                    # 长时间挂起可能导致抖音被系统杀死，重新拉起
                    self.runner.launch_app()
                    self._report(current_action="次日任务已自动恢复", executed_action="恢复执行")

                # 每轮重新读取最新关键词（前端可能修改了配置）
                keywords = self._reload_search_keywords()
                if not keywords:
                    logger.error("未在配置中找到 search.keywords，等待 60s 后重试")
                    self._report(current_action="未配置关键词，等待 60s 重试")
                    self._interruptible_sleep(60)
                    continue

                # 随机打乱关键词顺序，保证多设备之间执行顺序不同
                round_num += 1
                shuffled = list(keywords)
                random.shuffle(shuffled)
                logger.info(f"\n=== 第 {round_num} 轮关键词循环开始（共 {len(shuffled)} 个关键词，已随机打乱顺序）===")
                self._report(
                    current_action=f"第 {round_num} 轮循环：{len(shuffled)} 个关键词已随机排序",
                    executed_action=f"开始第 {round_num} 轮关键词循环",
                )

                for keyword in shuffled:
                    self._check_stop()
                    logger.info(f"\n>>> 开始处理关键词: {keyword} <<<")
                    self._process_single_keyword(keyword)

                    # 单个关键词处理完后检查日上限信号，触发则跳出本轮进入次日恢复
                    if self._daily_limit_reached:
                        logger.info("🛑 检测到日上限信号，跳出本轮关键词循环，进入次日恢复等待")
                        break

                # 一轮跑完，无间隔立即开始下一轮（除非已触发日上限）
                if not self._daily_limit_reached:
                    logger.info(f"=== 第 {round_num} 轮关键词循环完成，立即开始下一轮 ===")
                    self._report(current_action=f"第 {round_num} 轮循环完成，立即开始下一轮")
        except InterruptedError:
            logger.info("任务流被用户中断，退出无限循环")
            self._report(current_action="接收到人工指令，作业流安全挂起")
        except Exception as e:
            logger.error(f"任务流执行异常: {e}")
            self._report(current_action="触发自适应风控隔离，系统正在智能重试...")
        finally:
            self.runner.shutdown()

    def _reload_search_keywords(self):
        """从配置文件重新读取最新的搜索关键词列表。
        解决前端保存关键词后，任务实例仍使用初始化时缓存的旧关键词的问题。
        同时同步更新 self.config，使后续 B.1-B.4 等环节也能用到最新配置。
        """
        keywords = []
        config_path = self.config_path
        if config_path and os.path.isfile(config_path):
            try:
                with open(config_path, "r", encoding="utf-8") as f:
                    fresh_config = yaml.safe_load(f) or {}
                search_cfg = fresh_config.get('search', {}) or {}
                keywords = search_cfg.get('keywords', []) or []
                # 兼容旧配置格式
                if not keywords and search_cfg.get('keyword'):
                    keywords = [search_cfg['keyword']]
                # 同步更新内存配置，使后续环节也能用到最新配置
                if keywords:
                    self.config['search'] = search_cfg
                    logger.info(f"已从配置文件重新加载关键词: {keywords}")
            except Exception as exc:
                logger.warning(f"重新读取配置文件失败，使用内存中的旧配置: {exc}")
        # 兜底：使用内存中的旧配置
        if not keywords:
            keywords = self.config.get('search', {}).get('keywords', [])
            if not keywords:
                old_keyword = self.config.get('search', {}).get('keyword')
                if old_keyword:
                    keywords = [old_keyword]
        return keywords

    def _wait_until_next_day(self):
        """挂起任务流，循环等待到次日 0:00。
        等待期间每 60s 调用一次 _check_stop()，保证用户手动停止可立即响应。
        跨过 0:00 后返回，由调用方决定后续流程（DB 按当日表名统计，次日自然归零）。"""
        logger.info("💤 进入次日恢复等待模式（任务挂起，次日 0:00 自动恢复）")
        self._report(current_action="已达当日上限，挂起等待次日 0:00 自动恢复")
        while True:
            self._check_stop()  # 用户手动停止可立即响应
            now = datetime.datetime.now()
            tomorrow = (now + datetime.timedelta(days=1)).replace(
                hour=0, minute=0, second=0, microsecond=0
            )
            wait_seconds = (tomorrow - now).total_seconds()
            if wait_seconds <= 0:
                logger.info("🌅 已跨越 0:00，退出次日恢复等待，重新开始任务")
                return
            # 每分钟醒来一次，便于响应停止信号并打印心跳
            sleep_chunk = min(60.0, wait_seconds)
            logger.info(f"⏳ 距次日 0:00 还有 {int(wait_seconds)}s，休眠 {int(sleep_chunk)}s...")
            time.sleep(sleep_chunk)

    def _process_single_keyword(self, keyword):
        """处理单个关键词的完整流程"""
        # 重置防重状态
        self.last_share_token = None
        self.last_description = None
        self.current_keyword = keyword
        self.keyword_index += 1
        self.video_index = 0
        self._report(current_action=f"正在检索核心客群意向词：【{keyword}】", executed_action=f"开始关键词：{keyword}")

        # 1. 搜索
        self._check_stop()
        if not self.runner.run_action(EnterSearchAction, keyword):
            logger.warning(f"关键词 '{keyword}' 搜索失败，跳过当前关键词")
            self.runner.run_action(ResetToSearchAction)
            return
        self._report(executed_action=f"搜索关键词：{keyword}")

        # 2. 筛选（按配置中的排序方式：latest=最新发布 / most_liked=最多点赞）
        self._check_stop()
        sort_mode = self.config.get('search', {}).get('sort_by', 'latest')
        if sort_mode not in ('latest', 'most_liked'):
            sort_mode = 'latest'
        if not self.runner.run_action(ApplyFiltersAction, sort_mode=sort_mode):
            # 筛选失败的常见原因是坐标点击落到了搜索结果顶部的广告位，
            # 直接继续会让后续 EnterFirstVideoAction 在广告页找视频，链式误触。
            # 此处先重置回搜索页再重试一次，仍失败才使用默认排序。
            logger.warning("筛选未成功应用，重置后重试一次（避免链式误触广告）")
            self.runner.run_action(ResetToSearchAction)
            if self.runner.run_action(EnterSearchAction, keyword):
                if not self.runner.run_action(ApplyFiltersAction, sort_mode=sort_mode):
                    logger.warning("筛选二次失败，使用默认排序继续")
            else:
                logger.warning("重试搜索失败，使用默认排序继续")
        self._report(current_action=f"正在根据【{sort_mode}】精确洗量过滤...", executed_action="应用筛选条件")

        # 3. 进入第一个视频
        self._check_stop()
        success = self.runner.run_action(EnterFirstVideoAction)
        if not success:
            logger.warning(f"未能进入关键词 '{keyword}' 的视频流，跳过")
            self.runner.run_action(ResetToSearchAction)
            return
        self._report(current_action="正在检索目标公域流量池...", executed_action="进入视频流")

        self._interruptible_sleep(3)

        # 4. 开始循环刷视频
        self._video_loop()

        # 5. 当前关键词处理完毕，退回到搜索页，准备下一个
        self.runner.run_action(ResetToSearchAction)
        self._report(executed_action=f"完成关键词：{keyword}")

    def _reset_and_reenter_video_flow(self, reason):
        """状态恢复失败时重置当前关键词的视频流，避免单个视频异常终止整个关键词。"""
        if not self.current_keyword:
            return False

        logger.warning(f"尝试重置并重进视频流: {reason}")
        try:
            self.runner.run_action(ResetToSearchAction)
            self._interruptible_sleep(1)
            if not self.runner.run_action(EnterSearchAction, self.current_keyword):
                return False
            sort_mode = self.config.get('search', {}).get('sort_by', 'latest')
            if sort_mode not in ('latest', 'most_liked'):
                sort_mode = 'latest'
            self.runner.run_action(ApplyFiltersAction, sort_mode=sort_mode)
            if not self.runner.run_action(EnterFirstVideoAction):
                return False
            self._interruptible_sleep(2)
            return self._recover_to_video_page(f"{reason}-重进后确认", max_back=2)
        except InterruptedError:
            raise
        except Exception as exc:
            logger.warning(f"重置并重进视频流失败[{reason}]: {exc}")
            return False

    def _hard_reset_app(self, reason):
        """APP 级硬重启（Level 2.5 兜底）。

        当 back 多次无反应、_reset_and_reenter_video_flow 也失败时触发，
        通常意味着抖音 APP 整体冻结（ANR / UI 线程阻塞 / 系统弹窗卡死）。

        流程：
        1. 截图存证当前状态
        2. 杀抖音进程（清理冻结状态）
        3. 重连 uiautomator2（旧 socket 可能已失效）
        4. 重新拉起抖音（复用 launch_app 的 3 次重试逻辑）
        5. 重新搜索当前关键词 + 应用筛选 + 进入第一个视频

        严格约束（与现有架构兼容性）：
        - 不重建 AntiDetectionEngine（单例，保留 daily_limit 计数）
        - 不重置 current_keyword / last_share_token / last_description
        - 不重置 is_stopped / is_paused（用户停止指令优先）
        - 每一步插入 _check_stop()，用户可中断
        - 重启后回到当前关键词继续执行

        返回 True 表示硬重启成功并已回到视频页；False 表示失败，
        调用方应累加 hard_reset_failures，达到阈值后 sys.exit(1) 让 supervisor 接管。
        """
        if not self.current_keyword:
            logger.warning("硬重启失败：无当前关键词")
            return False

        logger.error(f"🔥 触发 APP 级硬重启：{reason}")
        self._report(current_action=f"APP 冻结检测，执行硬重启中（{reason}）")

        # 1. 截图存证（失败不阻断流程）
        try:
            ts = time.strftime("%Y%m%d_%H%M%S")
            logs_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "logs")
            os.makedirs(logs_dir, exist_ok=True)
            png_path = os.path.join(logs_dir, f"hard_reset_{ts}.png")
            try:
                self.runner.device.screenshot(png_path)
                logger.info(f"硬重启前截图已保存: {png_path}")
            except Exception:
                logger.debug("硬重启前截图失败（设备可能已无响应）")
        except Exception:
            pass

        # 2. 杀抖音进程（清理冻结状态）
        self._check_stop()
        try:
            logger.warning("硬重启步骤 1/4：杀抖音进程")
            self.runner.app_mgr.stop()
        except Exception as e:
            logger.warning(f"杀抖音进程异常（忽略，继续）：{e}")
        self._interruptible_sleep(2)

        # 3. 重连 uiautomator2（旧 socket 可能已失效）
        self._check_stop()
        try:
            logger.warning("硬重启步骤 2/4：重连 uiautomator2")
            new_d = self.runner.reconnect_device()
            if new_d is None:
                logger.error("硬重启失败：uiautomator2 重连失败")
                return False
        except Exception as e:
            logger.error(f"硬重启失败：重连异常 {e}")
            return False

        # 4. 重新拉起抖音（复用 launch_app 的 3 次重试逻辑）
        self._check_stop()
        try:
            logger.warning("硬重启步骤 3/4：重新拉起抖音")
            self.runner.launch_app()
        except Exception as e:
            logger.error(f"硬重启失败：launch_app 异常 {e}")
            return False

        # 5. 重新搜索当前关键词 + 应用筛选 + 进入第一个视频
        self._check_stop()
        try:
            logger.warning(f"硬重启步骤 4/4：重新搜索关键词 [{self.current_keyword}]")
            if not self.runner.run_action(EnterSearchAction, self.current_keyword):
                logger.error("硬重启失败：重新搜索失败")
                return False
            sort_mode = self.config.get('search', {}).get('sort_by', 'latest')
            if sort_mode not in ('latest', 'most_liked'):
                sort_mode = 'latest'
            # 筛选失败不阻断（已有 P0-2 重试逻辑兜底）
            self.runner.run_action(ApplyFiltersAction, sort_mode=sort_mode)
            if not self.runner.run_action(EnterFirstVideoAction):
                logger.error("硬重启失败：进入第一个视频失败")
                return False
            self._interruptible_sleep(2)
            # 最终确认在视频页
            if not self._recover_to_video_page("硬重启后确认", max_back=2):
                logger.error("硬重启失败：重启后未回到视频页")
                return False
        except InterruptedError:
            raise
        except Exception as e:
            logger.error(f"硬重启失败：重新进入视频流异常 {e}")
            return False

        logger.info(f"✅ APP 级硬重启成功，已恢复到关键词 [{self.current_keyword}] 的视频页")
        self._report(current_action=f"硬重启成功，已恢复执行（{self.current_keyword}）",
                     executed_action=f"APP 硬重启：{reason}")
        return True

    def _video_processing_timed_out(self, started_at):
        max_seconds = float(self.config.get('crawler', {}).get('max_seconds_per_video', 90))
        if time.time() - started_at > max_seconds:
            logger.warning(f"当前视频处理超过 {max_seconds:.0f}s，跳过当前视频")
            return True
        return False

    def _video_loop(self):
        """核心的边刷边互动循环"""
        video_count = 0
        max_videos = self.config.get('crawler', {}).get('max_videos_per_keyword', 10) # 默认刷10个测试
        max_daily_videos = self.config.get('crawler', {}).get('max_daily_videos', 100)
        recovery_failures = 0
        # APP 级硬重启失败计数：连续 2 次硬重启失败 → sys.exit 让 supervisor 接管
        hard_reset_failures = 0
        MAX_HARD_RESET_FAILURES = 2

        while video_count < max_videos:
            self._check_stop()
            video_started_at = time.time()

            # 每次刷视频前检查一次全局今日上限
            stats = self.db.get_daily_stats()
            if stats['videos'] >= max_daily_videos:
                logger.info(f"🛑 今日处理视频总数({stats['videos']})已达到最高上限({max_daily_videos})，挂起等待次日 0:00 自动恢复！")
                # 设置日上限信号，由外层 start() 进入次日恢复等待
                self._daily_limit_reached = True
                break

            video_count += 1
            logger.info(f"\n--- 正在处理第 {video_count}/{max_videos} 个视频 ---")
            self._report(current_action=f"高潜线索漏斗筛选中：[{video_count}/{max_videos}]")
            self._dismiss_video_context_menu_if_present()

            # A. 提取信息与防重卡死检测
            self._check_stop()
            if not self._recover_to_video_page("提取视频信息前", max_back=3):
                recovery_failures += 1
                if recovery_failures >= 3 or not self._reset_and_reenter_video_flow("提取视频信息前恢复失败"):
                    # Level 2 失败 → 触发 Level 2.5 APP 级硬重启
                    if not self._hard_reset_app("提取视频信息前-Level2失败"):
                        hard_reset_failures += 1
                        if hard_reset_failures >= MAX_HARD_RESET_FAILURES:
                            logger.critical(f"🔥 连续 {hard_reset_failures} 次硬重启失败，主动退出由 supervisor 接管")
                            self._report(current_action=f"系统严重故障，已触发进程级重启")
                            import sys
                            sys.exit(1)
                        logger.warning(f"硬重启失败 ({hard_reset_failures}/{MAX_HARD_RESET_FAILURES})，停止当前关键词")
                        break
                    # 硬重启成功，重置计数器继续当前关键词
                    recovery_failures = 0
                    hard_reset_failures = 0
                    continue
                continue

            stable, link_info = self._run_feature_safely(
                "提取视频信息/分享链接",
                lambda: self.runner.run_action(GetCurrentVideoLinkAction),
            )
            self._report(current_action="智能 正在多维分析目标客群画像...", executed_action="提取视频信息")
            if not stable:
                recovery_failures += 1
                if recovery_failures >= 3 or not self._reset_and_reenter_video_flow("提取视频信息后恢复失败"):
                    # Level 2 失败 → 触发 Level 2.5 APP 级硬重启
                    if not self._hard_reset_app("提取视频信息后-Level2失败"):
                        hard_reset_failures += 1
                        if hard_reset_failures >= MAX_HARD_RESET_FAILURES:
                            logger.critical(f"🔥 连续 {hard_reset_failures} 次硬重启失败，主动退出由 supervisor 接管")
                            self._report(current_action=f"系统严重故障，已触发进程级重启")
                            import sys
                            sys.exit(1)
                        logger.warning(f"硬重启失败 ({hard_reset_failures}/{MAX_HARD_RESET_FAILURES})，停止当前关键词")
                        break
                    recovery_failures = 0
                    hard_reset_failures = 0
                    continue
                continue
            recovery_failures = 0

            if link_info:
                url, share_token, description = link_info

                # 防重判断：如果连续刷到相同的视频（或已经滑到底了）
                is_duplicate = False
                if share_token and self.last_share_token and share_token == self.last_share_token:
                    logger.warning(f"检测到视频重复 (token一致)，可能已滑到底部")
                    is_duplicate = True
                elif description and self.last_description and description == self.last_description:
                    logger.warning(f"检测到视频重复 (文案一致)，可能已滑到底部")
                    is_duplicate = True

                if is_duplicate:
                    logger.info("结束当前关键词的视频循环")
                    break

                self.last_share_token = share_token
                self.last_description = description

                # B. 执行视频级互动
                video_id = share_token if share_token else str(hash(description))

                # 提取视频标题用于智能生成评论
                video_title = self._extract_title_from_description(description)

                # B.0 记录视频入库，如果已处理过则跳过
                is_new = self.db.record_video(video_id, self.current_keyword, url, note_title=video_title)
                if not is_new:
                    logger.info("⏭️ 视频今日已处理过，跳过互动环节")
                    self.db.update_video_detail(
                        video_id,
                        keyword_index=self.keyword_index,
                        process_status="skipped",
                        skip_reason="duplicate",
                        action_event={"t": _now_str(), "phase": "B.0", "msg": "视频今日已处理过"},
                    )
                else:
                    self.video_index += 1
                    logger.info("🎬 开始对新视频执行互动...")
                    logger.info(f"📝 当前视频标题: {video_title}")
                    # 初始化本视频详细记录
                    self.db.update_video_detail(
                        video_id,
                        keyword_index=self.keyword_index,
                        video_index=self.video_index,
                        process_status="processing",
                        action_event={"t": _now_str(), "phase": "B.0", "msg": f"开始处理: {video_title}"},
                    )

                    # 全局前置：点赞
                    self._global_pre_action_like(video_id, video_started_at)

                    # 模式分流
                    mode = self._resolve_business_mode()
                    pipeline_ok = True
                    if mode == 1:
                        # 作者私信流：关注 + 私信
                        self._pipeline_author_dm(video_id, video_title, video_started_at)
                        pipeline_ok = self._recover_after_pipeline(1, "作者私信流结束")
                    elif mode == 2:
                        # 评论区截流：打开面板 → 发主评 → 截流/私信 → 关闭面板
                        self._pipeline_comment_ecosystem(video_id, video_title, video_started_at)
                        pipeline_ok = self._recover_after_pipeline(2, "评论区截流结束")
                    elif mode == 3:
                        # 模式3：自定义评论截流（自定义主评论 + 意向识别 + 自定义楼中楼回复）
                        # 上游"搜索→视频"链路由 _video_loop 复用，handler 仅接管评论区内的逻辑
                        self._pipeline_mode3_custom_comment(video_id, video_title, video_started_at)
                        pipeline_ok = self._recover_after_pipeline(3, "自定义评论截流结束")
                    elif mode == 4:
                        # 模式4：搜索→视频→作者主页→粉丝数判断→私信
                        # 阶段一（参考模式三前半）上游链路由 _video_loop 复用，
                        # 阶段二（借鉴模式一后半）右滑进主页+粉丝数判断+私信由 handler 接管
                        self._pipeline_mode4_author_dm(video_id, video_title, video_started_at)
                        pipeline_ok = self._recover_after_pipeline(4, "搜索→作者主页→私信结束")
                    elif mode == 5:
                        # 模式5：智能深度挖掘客户（智能评论+智能意向识别+楼中楼回复+同步私信）
                        # 上游"搜索→视频"链路由 _video_loop 复用，handler 仅接管评论区内的逻辑
                        self._pipeline_mode5_zhineng_mining(video_id, video_title, video_started_at)
                        pipeline_ok = self._recover_after_pipeline(5, "智能深度挖掘客户结束")
                    else:
                        logger.info("模式0：仅执行全局点赞，无额外互动")

                    # 标记本视频处理完成
                    self.db.update_video_detail(video_id, process_status="completed" if pipeline_ok else "error")

            else:
                logger.warning("无法提取当前视频信息，跳过互动环节")

            # 打印实时进度
            stats = self.db.get_daily_stats()
            logger.info(f"📊 实时数据 -> 视频:{stats['videos']} | 赞:{stats['likes']} | 评:{stats['comments']} | 关:{stats['follows']}")

            # C. 划到下一个视频
            self._check_stop()
            if not self._recover_to_video_page("滑动下一个视频前", max_back=4):
                recovery_failures += 1
                if recovery_failures >= 3 or not self._reset_and_reenter_video_flow("滑动前恢复失败"):
                    # Level 2 失败 → 触发 Level 2.5 APP 级硬重启
                    if not self._hard_reset_app("滑动前-Level2失败"):
                        hard_reset_failures += 1
                        if hard_reset_failures >= MAX_HARD_RESET_FAILURES:
                            logger.critical(f"🔥 连续 {hard_reset_failures} 次硬重启失败，主动退出由 supervisor 接管")
                            self._report(current_action=f"系统严重故障，已触发进程级重启")
                            import sys
                            sys.exit(1)
                        logger.warning(f"硬重启失败 ({hard_reset_failures}/{MAX_HARD_RESET_FAILURES})，停止当前关键词")
                        break
                    recovery_failures = 0
                    hard_reset_failures = 0
                    continue
                continue
            recovery_failures = 0
            hard_reset_failures = 0  # 正常滑动成功，重置硬重启失败计数

            # 随机行为模拟：小概率快速划过（不执行互动）
            if not BehaviorRandomizer.maybe_fast_scroll(self.runner.device):
                # 正常滑动到下一个视频
                self._report(current_action="智能流转至下一个高潜流量节点")
                self.runner.run_action(SwipeNextVideoAction)

            # 加固1：下滑后立即检测首页流逃逸（填补下滑到下一轮检测之间的间隙）
            # 抖音偶发会在下滑时插入推荐流，若不立即捕获会停留在首页刷视频。
            # 检测到则立即重置回搜索流，避免在首页停留。
            self._check_stop()
            if self._is_home_feed_page():
                logger.warning("下滑后立即检测到首页推荐流逃逸，触发重置回搜索流")
                self._report(current_action="检测到首页流逃逸，正在重置回搜索流")
                if not self._reset_and_reenter_video_flow("下滑后首页流逃逸"):
                    logger.warning("下滑后首页流逃逸重置失败，将在下一轮循环继续尝试恢复")
                    recovery_failures += 1
                else:
                    logger.info("下滑后首页流逃逸已恢复，继续下一轮循环")
                continue

            if self._selected_feature_chain_enabled():
                logger.debug("执行功能选择已启用，跳过回看/首页推荐流随机行为")
            else:
                # 随机行为模拟：小概率回看上一个视频
                BehaviorRandomizer.maybe_rewind(self.runner.device)

                # 随机行为模拟：小概率切到首页推荐流浏览
                BehaviorRandomizer.maybe_browse_home_feed(self.runner.device)

            # 随机行为模拟：小概率长停顿（模拟走神）
            BehaviorRandomizer.maybe_pause_and_think()

            # 随机停留（使用配置的防风控参数）
            min_stay = self.config.get('crawler', {}).get('min_video_stay', 5)
            max_stay = self.config.get('crawler', {}).get('max_video_stay', 12)
            stay_time = random.uniform(min_stay, max_stay)
            long_watch_triggered = 0

            # 15% 概率长停留（模拟看完整个视频）— 受概率决策总开关控制
            # 极速测试模式下跳过长停留，保证测试快速性
            turbo_enabled = bool(self.config.get('anti_detection', {}).get('turbo_test_mode', {}).get('enabled', False))
            if not turbo_enabled and self._probability_allows('long_watch'):
                stay_time += random.uniform(5.0, 15.0)
                long_watch_triggered = 1
                logger.info(f"📺 长停留模式: 预计停留 {stay_time:.1f} 秒")

            logger.info(f"等待 {stay_time:.1f} 秒后处理下一个视频...")
            self._interruptible_sleep(stay_time)

            # 记录本视频停留时长与长停留标记到数据库
            try:
                self.db.update_video_detail(
                    video_id,
                    stay_duration=round(stay_time, 1),
                    long_watch=long_watch_triggered,
                    action_event={"t": _now_str(), "phase": "C", "msg": f"停留 {stay_time:.1f}s{'(长停留)' if long_watch_triggered else ''}"},
                )
            except Exception:
                pass

    def _extract_title_from_description(self, description):
        """从视频描述中提取标题"""
        if not description:
            return self.current_keyword or "当前视频"

        lines = []
        for raw_line in str(description).splitlines():
            line = raw_line.strip()
            if not line:
                continue
            line = re.sub(r"http[s]?://\S+", "", line).strip()
            if 6 <= len(line) <= 60:
                lines.append(line)

        return lines[0] if lines else (self.current_keyword or "当前视频")
