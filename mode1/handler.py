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
from dy.actions.interaction import FollowAuthorAction

logger = logging.getLogger(__name__)


def _now_str() -> str:
    """当前时间字符串，用于 action_event 时间戳（与 task_runner._now_str 对齐）。"""
    return datetime.datetime.now().strftime("%H:%M:%S")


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

        # ===== 视频页就绪确认（参照模式3的闭环逻辑） =====
        # 确认当前确实在视频播放页，否则尝试恢复
        self.tf._check_stop()
        if not self.tf._recover_to_video_page("Mode1-执行前确认视频页"):
            logger.warning("[Mode1] 执行前无法确认视频页，尝试重置并重进视频流")
            self.db.update_video_detail(video_id, action_event={
                "t": _now_str(), "phase": "B.2", "msg": "视频页未就绪，尝试重进",
            })
            # 尝试重置并重进视频流（参照模式3的恢复策略）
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
                FollowAuthorAction,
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
