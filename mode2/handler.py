"""模式2 核心业务逻辑：评论区截流。

完整操作步骤（对齐用户要求）：
    步骤1: 打开抖音              （上游 _video_loop）
    步骤2: 点击搜索框            （上游 EnterSearchAction）
    步骤3: 搜索关键词            （上游 EnterSearchAction）
    步骤4: 点开评论区            （handler → OpenCommentSectionAction）
    步骤5: 先评论                （handler → PostCommentAction 发 智能 主评）
    步骤6: 识别意向客户          （handler → ProcessCommentSectionAction 扫描）
    步骤7: 楼中楼意向客户评论    （handler → ProcessCommentSectionAction 楼中楼回复）
    步骤8: 私信意向客户          （handler → CommentLeadPmAction 私信评论者）

调用契约：
    handler = Mode2Handler(task_flow)
    handler.execute(video_id, video_title, video_started_at)

上游链路（步骤1-3）由 task_runner._video_loop 负责，handler 仅接管
"步骤4 点开评论区 → 步骤5 先评论 → 步骤6 识别意向客户 → 步骤7 楼中楼回复
→ 步骤8 私信意向客户"段；结束后由 _video_loop 调用 SwipeNextVideoAction
触发 d.swipe() 切换视频。

设计要点：
    1. 一次打开闭环：评论区只展开一次，步骤5-8 在同一展开面板内闭环完成，
       避免反复打开评论区造成页面状态污染。
    2. 步骤6+7 合并：ProcessCommentSectionAction 扫描评论时命中意向即立即
       发送楼中楼回复（识别 → 回复一体化），保证截流时效性。
    3. 步骤8 私信链路：可选启用，命中意向客户后进入评论者主页发私信，
       完成后返回评论区/视频页。
"""
from __future__ import annotations

import datetime
import logging
import random
import re

# 复用模式2 已成熟的动作类（代码绝对复用）
from dy.actions.commenting import (
    PostCommentAction,
    OpenCommentSectionAction,
    ProcessCommentSectionAction,
    CommentLeadPmAction,
)
from dy.actions.locators import TikTokLocators as L

logger = logging.getLogger(__name__)


def _now_str() -> str:
    """当前时间字符串，用于 action_event 时间戳（与 task_runner._now_str 对齐）。"""
    return datetime.datetime.now().strftime("%H:%M:%S")


class Mode2Handler:
    """模式2：评论区截流处理器。

    设计要点：
        1. 一次打开闭环：评论区只展开一次，发主评 + 截流 + 私信在同一展开
           面板内闭环完成，避免反复打开评论区造成页面状态污染。
        2. 双段动作：[动作1] 发 智能 主评论；[动作2] 截流 + 楼中楼私信评论者。
        3. 截流 + 私信链路下沉到 _run_comment_lead_safely（B.4 + B.5），
           复用 ProcessCommentSectionAction / CommentLeadPmAction，禁止重写。
    """

    def __init__(self, task_flow):
        """注入 TikTokTaskFlow 实例，复用其 runner / anti / db / 状态机。"""
        self.tf = task_flow
        # 注意：不缓存 self.d，改为 @property 动态获取，
        # 确保 BaseAction 重连设备后 handler 能立即用到新的 u2_device 实例。
        self.config = task_flow.config
        self.db = task_flow.db
        self.anti = task_flow.anti
        # 复用 task_flow 的 reply_agent（智能 评论生成器）
        self.reply_agent = task_flow.reply_agent

    @property
    def d(self):
        """动态获取最新设备实例（重连后自动跟随 task_flow.runner.device）。"""
        return self.tf.runner.device

    # ============================================================
    # 首页流逃逸检测（模式2 专用，不影响其他模式）
    # ============================================================
    def _is_home_feed_strict(self) -> bool:
        """严格检测当前是否在首页推荐流（模式2 专用）。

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
                f"模式2 检测到首页流关键词: {matched_tabs}，判定为首页推荐流")
            return True
        except Exception as exc:
            logger.debug(f"模式2 检测首页流失败: {exc}")
            return False

    # ============================================================
    # 对外主入口
    # ============================================================
    def execute(self, video_id: str, video_title: str,
                video_started_at: float) -> dict:
        """执行模式2 完整链路：一次打开评论区 → 发主评 → 截流 + 私信 → 关闭面板。

        返回 dict：
            {
                "comment_sent": bool,         # 主评论是否发送成功
                "lead_reply_sent": bool,      # 楼中楼回复是否发送
                "lead_pm_sent": bool,         # 楼中楼私信是否发送
                "lead_pm_reason": str,        # 私信跳过/失败原因
                "recovered": bool,            # 最终是否回弹至视频页
                "skipped": bool,              # 是否因限额/概率/功能关闭而跳过
                "skip_reason": str,           # 跳过原因（skipped=True 时填充）
            }
        """
        result = {
            "comment_sent": False,
            "lead_reply_sent": False,
            "lead_pm_sent": False,
            "lead_pm_reason": "",
            "recovered": False,
            "skipped": False,
            "skip_reason": "",
        }

        # ===== 首页流逃逸检测（严格版，确保在关键词搜索视频流中执行） =====
        if self._is_home_feed_strict():
            logger.warning("模式2 检测到首页推荐流逃逸，重新进入关键词搜索")
            self.db.update_video_detail(video_id, action_event={
                "t": _now_str(), "phase": "B.3", "msg": "首页流逃逸，重新搜索",
            })
            self.tf._reset_and_reenter_video_flow("模式2-首页流逃逸")
            result["skipped"] = True
            result["skip_reason"] = "首页流逃逸"
            return result

        # ===== 视频页就绪确认（参照模式3的闭环逻辑） =====
        # 确认当前确实在视频播放页，否则尝试恢复
        self.tf._check_stop()
        if not self.tf._recover_to_video_page("Mode2-执行前确认视频页"):
            logger.warning("[Mode2] 执行前无法确认视频页，尝试重置并重进视频流")
            self.db.update_video_detail(video_id, action_event={
                "t": _now_str(), "phase": "B.3", "msg": "视频页未就绪，尝试重进",
            })
            # 尝试重置并重进视频流（参照模式3的恢复策略）
            if not self.tf._reset_and_reenter_video_flow("Mode2-视频页未就绪"):
                logger.error("[Mode2] 重置并重进视频流失败，跳过本视频")
                self.db.update_video_detail(video_id, action_event={
                    "t": _now_str(), "phase": "B.3", "msg": "重进视频流失败",
                })
                result["skipped"] = True
                result["skip_reason"] = "视频页未就绪"
                return result

        # ===== 步骤0：单视频硬超时熔断 =====
        if self.tf._video_processing_timed_out(video_started_at):
            logger.warning("视频处理超时，跳过评论区截流")
            self.db.update_video_detail(video_id, action_event={
                "t": _now_str(), "phase": "B.3", "msg": "跳过(超时)",
            })
            result["skipped"] = True
            result["skip_reason"] = "超时"
            return result

        # ===== 步骤1：功能开关校验 =====
        # 当 business_mode=2 显式设置时，隐含启用视频评论 + 评论区截流，
        # 不依赖 enable_video_comment / enable_comment_lead 独立开关
        business_mode = self.config.get('interaction', {}).get('business_mode')
        enable_comment = self.tf._interaction_enabled("enable_video_comment")
        enable_lead = self.tf._interaction_enabled("enable_comment_lead")
        if business_mode == 2:
            if not enable_comment:
                logger.warning("business_mode=2 隐含启用视频评论，"
                               "忽略 enable_video_comment=false")
                enable_comment = True
            if not enable_lead:
                logger.warning("business_mode=2 隐含启用评论区截流，"
                               "忽略 enable_comment_lead=false")
                enable_lead = True

        if not enable_comment and not enable_lead:
            logger.info("已关闭功能: 视频评论 + 评论区截流，跳过")
            self.db.update_video_detail(video_id, action_event={
                "t": _now_str(), "phase": "B.3",
                "msg": "功能关闭:评论区链路",
            })
            result["skipped"] = True
            result["skip_reason"] = "功能关闭"
            return result

        # ===== 步骤2：生成 智能 评论（供 [动作1] 使用） =====
        comment_text = ""
        if enable_comment and self.anti.can_do('comment') \
                and self.tf._probability_allows('comment'):
            comment_text = self.reply_agent.generate_reply(
                title=video_title,
                keyword=self.tf.current_keyword or "",
            ) or ""

        # ===== 步骤3：确定 B.4/B.5 策略 =====
        enable_lead_pm = False
        lead_quota_ok = (self.anti.can_do('comment')
                         and self.tf._probability_allows('comment_lead'))

        if enable_lead and lead_quota_ok:
            enable_lead_pm = self.tf._interaction_enabled("enable_comment_lead_pm")
            if enable_lead_pm:
                if not self.anti.can_do('lead_pm'):
                    enable_lead_pm = False
                    logger.info("B.5 跳过：lead_pm 限额已满")
                    self.db.update_video_detail(video_id, action_event={
                        "t": _now_str(), "phase": "B.5",
                        "msg": "跳过(lead_pm限额)",
                    })
                elif not self.tf._probability_allows('lead_pm'):
                    enable_lead_pm = False
                    logger.info("B.5 跳过：概率决策")
                    self.db.update_video_detail(video_id, action_event={
                        "t": _now_str(), "phase": "B.5",
                        "msg": "跳过(概率)",
                    })

        has_work = bool(comment_text) or (enable_lead and lead_quota_ok)
        if not has_work:
            logger.info("评论区链路无可执行动作（无评论+无限额），跳过")
            result["skipped"] = True
            result["skip_reason"] = "无可执行动作"
            return result

        # ===== 步骤4：点开评论区 =====
        self.tf._check_stop()
        if not self.tf._recover_to_video_page("评论区截流-执行前"):
            logger.warning("步骤4: 点开评论区前无法确认视频页，跳过")
            self.db.update_video_detail(video_id, action_event={
                "t": _now_str(), "phase": "B.3", "msg": "跳过(不在视频页)",
            })
            result["skipped"] = True
            result["skip_reason"] = "不在视频页"
            return result

        self.tf._report(current_action="步骤4: 点开评论区")
        logger.info("【模式2·步骤4】点开评论区")
        opened = self.tf.runner.run_action(OpenCommentSectionAction)
        self.tf._dismiss_video_context_menu_if_present()
        opened_state = self.tf._detect_page_state()
        logger.info(f"评论区截流-打开评论区后状态: {opened_state}")
        if not opened or opened_state not in ("comment_panel", "input_or_chat"):
            if opened and (self.tf._resource_exists(L.COMMENT_CARD_CONTAINER_ID, timeout=0.5)
                           or self.tf._resource_exists(L.COMMENT_LIST_CONTAINER, timeout=0.5)):
                logger.info("评论区已打开（直接容器检测通过）")
            else:
                logger.warning(f"评论区未可靠打开，当前状态: {opened_state}")
                self.tf._recover_to_video_page("评论区截流-打开失败后")
                self.db.update_video_detail(video_id, action_event={
                    "t": _now_str(), "phase": "B.3", "msg": "打开评论区失败",
                })
                result["skip_reason"] = "打开评论区失败"
                return result

        # ===== 步骤5：先评论（在展开的评论区发 智能 主评） =====
        if comment_text:
            self.tf._check_stop()
            self.tf._report(current_action="步骤5: 发送智能主评论")
            logger.info(f"【模式2·步骤5】先评论：{comment_text[:50]}")
            if self.reply_agent.is_enabled():
                logger.info(f"🤖 智能 生成回复: {comment_text}")
            self.db.save_zhineng_reply(video_id, note_title=video_title,
                                  zhineng_reply=comment_text)
            try:
                commented = self.tf.runner.run_action(PostCommentAction, comment_text)
            except InterruptedError:
                raise
            except Exception as exc:
                logger.error(f"发主评异常: {exc}")
                commented = False
            if commented:
                self.db.update_interaction(video_id, "comment")
                self.tf._report(executed_action="发布视频评论")
                self.db.update_video_detail(video_id, action_event={
                    "t": _now_str(), "phase": "B.3",
                    "msg": f"评论已发布: {comment_text[:30]}",
                })
                result["comment_sent"] = True
            else:
                self.db.update_video_detail(video_id, action_event={
                    "t": _now_str(), "phase": "B.3", "msg": "评论发送失败",
                })
            self.tf._interruptible_sleep(random.uniform(0.8, 2.0))
        elif enable_comment:
            self.db.save_zhineng_reply(video_id, note_title=video_title, zhineng_reply="")
            logger.info("未生成可发布的回复，跳过评论环节。")
            self.db.update_video_detail(video_id, action_event={
                "t": _now_str(), "phase": "B.3", "msg": "智能未生成评论",
            })

        # ===== 步骤6+7+8：识别意向客户 → 楼中楼回复 → 私信意向客户 =====
        # ProcessCommentSectionAction 内部完成"步骤6 识别 + 步骤7 楼中楼回复"一体化；
        # CommentLeadPmAction 完成"步骤8 私信意向客户"。
        if enable_lead and lead_quota_ok:
            self.tf._check_stop()
            self.tf._report(current_action="步骤6: 识别意向客户 + 步骤7: 楼中楼回复")
            logger.info("【模式2·步骤6】识别意向客户 + 【步骤7】楼中楼意向客户评论")
            lead_result = self._run_comment_lead_safely(
                video_title, self.tf.current_keyword or "",
                enable_lead_pm=enable_lead_pm,
                video_started_at=video_started_at,
                already_open=True,
            )
            # 步骤6+7 结果记录
            if lead_result.get("lead_reply_sent"):
                result["lead_reply_sent"] = True
                reply_count = max(lead_result.get("lead_reply_fallback_count", 0), 1)
                for _ in range(reply_count):
                    self.db.update_interaction(video_id, "comment")
                action_msg = (f"楼中楼回复已发送 ×{reply_count}"
                              if reply_count > 1 else "楼中楼回复已发送")
                logger.info(f"【模式2·步骤7】楼中楼回复已发送 ×{reply_count}")
                self.db.update_video_detail(
                    video_id, lead_sent=1,
                    intent_comment=lead_result.get("lead_comment_text", ""),
                    lead_reply=lead_result.get("lead_reply_text", ""),
                    action_event={"t": _now_str(), "phase": "B.4", "msg": action_msg},
                )
            else:
                logger.info("【模式2·步骤6】未识别到意向客户，跳过楼中楼回复")
                self.db.update_video_detail(video_id, action_event={
                    "t": _now_str(), "phase": "B.4",
                    "msg": "评论区截流完成(未发送回复)",
                })

            # 步骤8：私信意向客户
            fallback_pm_count = lead_result.get("lead_pm_fallback_count", 0)
            if lead_result.get("lead_pm_sent"):
                self.db.update_interaction(video_id, "lead_pm")
                self.tf._report(executed_action="步骤8: 私信意向客户完成")
                logger.info("【模式2·步骤8】私信意向客户已发送")
                self.db.update_video_detail(
                    video_id, lead_pm_sent=1,
                    action_event={"t": _now_str(), "phase": "B.5",
                                  "msg": "楼中楼私信已发送"},
                )
                result["lead_pm_sent"] = True
            elif fallback_pm_count > 0:
                for _ in range(fallback_pm_count):
                    self.db.update_interaction(video_id, "lead_pm")
                self.tf._report(
                    executed_action=f"步骤8: 兜底私信意向客户 ×{fallback_pm_count}")
                logger.info(f"【模式2·步骤8】兜底私信意向客户 ×{fallback_pm_count}")
                self.db.update_video_detail(
                    video_id, lead_pm_sent=1,
                    action_event={"t": _now_str(), "phase": "B.5",
                                  "msg": f"兜底私信已发送({fallback_pm_count}人)"},
                )
                result["lead_pm_sent"] = True
            else:
                reason = lead_result.get("lead_pm_reason", "unknown")
                result["lead_pm_reason"] = reason
                if reason in ("skipped", "lead_reply_not_sent"):
                    logger.info(f"【模式2·步骤8】跳过私信: {reason}")
                    self.db.update_video_detail(video_id, action_event={
                        "t": _now_str(), "phase": "B.5",
                        "msg": f"跳过({reason})",
                    })
                else:
                    logger.warning(f"【模式2·步骤8】私信意向客户失败: {reason}")
                    self.db.update_video_detail(video_id, action_event={
                        "t": _now_str(), "phase": "B.5",
                        "msg": f"私信失败({reason})",
                    })
        elif not enable_lead:
            self.db.update_video_detail(video_id, action_event={
                "t": _now_str(), "phase": "B.4", "msg": "功能关闭:评论区截流",
            })
        else:
            self.db.update_video_detail(video_id, action_event={
                "t": _now_str(), "phase": "B.4",
                "msg": "跳过截流(comment限额/概率)",
            })

        # ===== 步骤7：确保评论区已关闭并恢复到视频页 =====
        result["recovered"] = self.tf._recover_to_video_page(
            "评论区截流-最终恢复", max_back=4)
        return result

    # ============================================================
    # 评论区截流 + 楼中楼私信评论者（B.4 + B.5）
    # ============================================================
    def _run_comment_lead_safely(self, video_title, keyword,
                                 enable_lead_pm=False,
                                 video_started_at=None,
                                 already_open=False):
        """评论区截流 + 楼中楼私信评论者（B.4 + B.5）。

        当 enable_lead_pm=True 时，B.4 发现意向评论后不关闭评论区，直接在
        评论区打开状态下执行 B.5。
        返回 dict:
            {
                "recovered": bool,
                "lead_reply_sent": bool,
                "lead_pm_sent": bool,
                "lead_pm_reason": str,
                "lead_pm_fallback_count": int,
                "lead_reply_fallback_count": int,
                "lead_comment_text": str,
                "lead_reply_text": str,
            }
        """
        feature_name = "评论区智能截流/楼中楼回复"
        # FIX(单视频卡死): 把 max_seconds_per_video 预算换算成绝对截止时间戳，
        # 下沉给 B.4 评论区扫描循环和 B.5 私信链路，使最耗时的楼中楼/私信全链路
        # 也受单视频熔断约束，而不是只在 B.x 之间做检查点。
        deadline_ts = None
        if video_started_at is not None:
            max_seconds = float(self.config.get('crawler', {})
                                .get('max_seconds_per_video', 90))
            deadline_ts = video_started_at + max_seconds
        if not already_open:
            before_state = self.tf._detect_page_state()
            logger.info(f"功能前状态[{feature_name}]: {before_state}")
            if not self.tf._recover_to_video_page(f"{feature_name}-执行前"):
                logger.warning(f"跳过功能[{feature_name}]：执行前无法确认视频页")
                return {
                    "recovered": False, "lead_reply_sent": False,
                    "lead_pm_sent": False, "lead_pm_reason": "pre_recover_failed",
                }

        lead_reply_sent = False
        lead_pm_sent = False
        lead_pm_reason = "skipped"
        comment_section_open = False  # 跟踪评论区是否仍打开（B.5 需要在此状态下执行）
        pm_executed = False  # FIX-02: 标记 B.5 是否执行过，决定关闭评论区的方式
        action_instance = None
        # 提前初始化，避免 try 内早抛异常后 return 处引用未定义变量（NameError）
        lead_pm_fallback_count = 0
        lead_reply_fallback_count = 0
        lead_comment_text = ""
        lead_reply_text = ""
        try:
            if not already_open:
                opened = self.tf.runner.run_action(OpenCommentSectionAction)
                self.tf._dismiss_video_context_menu_if_present()
                opened_state = self.tf._detect_page_state()
                logger.info(f"功能中状态[打开评论区后]: {opened_state}")
                if not opened or opened_state not in ("comment_panel", "input_or_chat"):
                    if opened and (self.tf._resource_exists(L.COMMENT_CARD_CONTAINER_ID, timeout=0.5)
                                   or self.tf._resource_exists(L.COMMENT_LIST_CONTAINER, timeout=0.5)):
                        logger.info("评论区已打开（直接容器检测通过，忽略 _detect_page_state 误判）")
                    else:
                        logger.warning(f"评论区未可靠打开，当前状态: {opened_state}")
                        recovered = self.tf._recover_to_video_page(f"{feature_name}-打开失败后")
                        return {
                            "recovered": recovered, "lead_reply_sent": False,
                            "lead_pm_sent": False, "lead_pm_reason": "open_failed",
                        }

            self.tf._check_stop()
            # 手动实例化 ProcessCommentSectionAction，以便读取 lead_comment_node 供 B.5 使用
            action_instance = ProcessCommentSectionAction(
                u2_device=self.tf.runner.device,
                app_manager=self.tf.runner.app_mgr,
                config=self.config,
                video_title=video_title,
                keyword=keyword,
                check_stop_callback=self.tf._check_stop,
                keep_open_after_lead=enable_lead_pm,  # B.5 启用时不关闭评论区
                deadline_ts=deadline_ts,  # FIX: 评论区扫描/楼中楼发送纳入单视频时间预算
                enable_lead_pm=enable_lead_pm,  # 传递私信启用状态，供内联私信使用
            )
            # 注入重连回调，使硬超时保底机制生效
            action_instance._reconnect_callback = self.tf.runner.reconnect_device
            action_instance.perform()
            # 读取意向评论节点信息
            lead_comment_node = getattr(action_instance, 'lead_comment_node', None)
            lead_reply_sent = bool(getattr(action_instance, 'lead_reply_sent', False))
            # FIX-05: 同时读取意向评论文本，供 B.5 重新定位节点
            lead_comment_text = getattr(action_instance, 'lead_comment_text', '') or ''
            # 读取 智能 生成的回复文本，供 DB 记录
            lead_reply_text = getattr(action_instance, 'lead_reply_text', '') or ''
            # 兜底策略私信计数（_fallback_reply_and_dm_top_comments 内部完成的私信）
            lead_pm_fallback_count = int(getattr(action_instance, 'lead_pm_sent_count', 0) or 0)
            # 兜底回复人数（用于准确统计楼中楼回复条数，避免用私信数反推）
            lead_reply_fallback_count = int(getattr(action_instance, 'lead_reply_fallback_count', 0) or 0)
            # 内联私信完成标志（用于跳过 B.5）
            inline_pm_completed = bool(getattr(action_instance, 'inline_pm_completed', False))

            if enable_lead_pm and lead_comment_node is not None:
                comment_section_open = True  # keep_open_after_lead=True 时评论区仍打开
            if lead_comment_node is not None:
                logger.info("B.4 已保存意向评论节点，可供 B.5 私信评论者使用")

            # 检查内联私信是否已完成，如果完成则跳过 B.5。
            # 注意：必须同时满足 lead_comment_node is None，防止"部分内联成功、部分失败"时
            # 失败的 lead 被遗漏（inline_pm_completed 为 True 但当前仍有未处理 lead）。
            if inline_pm_completed and lead_comment_node is None:
                logger.info("内联私信已完成且当前无未处理 lead，跳过 B.5")
                lead_pm_sent = True  # 标记私信已发送（由内联完成）
                lead_pm_reason = "inline_pm_completed"
                pm_executed = True  # 标记私信已执行，避免后续关闭评论区逻辑出错

            # B.5 楼中楼私信评论者（在评论区仍打开的状态下执行）
            # 条件：启用私信 + 回复已发送 + 有评论节点 + 内联私信未完成
            elif enable_lead_pm and lead_reply_sent and lead_comment_node is not None:
                logger.info("B.5 开始执行楼中楼私信评论者（评论区仍打开状态）")
                pm_action = CommentLeadPmAction(
                    u2_device=self.tf.runner.device,
                    app_manager=self.tf.runner.app_mgr,
                    config=self.config,
                    lead_comment_node=lead_comment_node,
                    lead_comment_text=lead_comment_text,  # FIX-05: 传文本以便重新定位节点
                    check_stop_callback=self.tf._check_stop,  # FIX: 停止指令可即时打断 B.5
                    deadline_ts=deadline_ts,               # FIX: B.5 纳入单视频时间预算
                )
                # 注入重连回调，使硬超时保底机制生效
                pm_action._reconnect_callback = self.tf.runner.reconnect_device
                pm_executed = True  # FIX-02: 标记 B.5 已执行
                try:
                    pm_result = pm_action.perform()
                except Exception as exc:
                    logger.error(f"B.5 执行异常: {exc}")
                    pm_result = {"pm_sent": False, "reason": "exception"}
                if isinstance(pm_result, dict):
                    lead_pm_sent = pm_result.get("pm_sent", False)
                    lead_pm_reason = pm_result.get("reason", "unknown")
                comment_section_open = True  # B.5 可能修改了页面状态，需要关闭评论区
            elif enable_lead_pm and not lead_reply_sent:
                lead_pm_reason = "lead_reply_not_sent"
        except InterruptedError:
            raise
        except Exception as exc:
            logger.error(f"功能[{feature_name}]执行异常: {exc}")

        # FIX-02: B.5 执行后页面在评论者私信聊天页，调用 _close_comment_section 路径不匹配，
        # 改为直接用 _recover_to_video_page 由状态机统一处理 chat→profile→comment_panel→video 多层返回。
        # 仅当未执行 B.5 且评论区仍打开时，才用 _close_comment_section 关闭评论区。
        if comment_section_open:
            if pm_executed:
                logger.info("B.5 已执行，页面可能在聊天页，用状态机恢复到视频页")
                self.tf._recover_to_video_page(f"{feature_name}-B.5私信后恢复", max_back=6)
            else:
                try:
                    if action_instance is not None:
                        action_instance._close_comment_section()
                    else:
                        self.tf._recover_to_video_page(f"{feature_name}-关闭评论区")
                except Exception as exc:
                    logger.warning(f"关闭评论区异常: {exc}")

        after_state = self.tf._detect_page_state()
        logger.info(f"功能后状态[{feature_name}]: {after_state}")
        recovered = self.tf._recover_to_video_page(f"{feature_name}-执行后")
        if not recovered:
            logger.warning(f"功能[{feature_name}]后恢复失败，跳过当前视频剩余功能")
        return {
            "recovered": recovered,
            "lead_reply_sent": lead_reply_sent,
            "lead_pm_sent": lead_pm_sent,
            "lead_pm_reason": lead_pm_reason,
            "lead_pm_fallback_count": lead_pm_fallback_count,
            "lead_reply_fallback_count": lead_reply_fallback_count,
            "lead_comment_text": lead_comment_text,
            "lead_reply_text": lead_reply_text,
        }
