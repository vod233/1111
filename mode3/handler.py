"""模式3 核心业务逻辑：自定义评论截流。

调用契约：
    handler = Mode3Handler(task_flow)
    handler.execute(video_id, video_title, video_started_at)

上游链路（搜索关键词 → 进入第一个视频 → 视频页就绪）由 task_runner._video_loop
负责，handler 仅接管"打开评论区 → 发主评 → 楼中楼滚动审查 → 关闭面板"四段，
关闭面板后由 _video_loop 调用 SwipeNextVideoAction 触发 d.swipe() 切换视频，
满足"无损回弹 + 触发下滑 + 重置单片状态"的防御性要求。
"""
from __future__ import annotations

import datetime
import logging
import random
import time
from typing import List, Optional, Set, Tuple

# 复用模式2 已成熟的动作类与辅助函数（代码绝对复用）
from dy.actions.commenting import (
    PostCommentAction,
    OpenCommentSectionAction,
    _find_bottom_edit_text,
    _send_text_from_focused_input,
    _close_comment_input_if_open,
    _click_node_center,
    _is_visible_enabled,
)
from dy.actions.locators import TikTokLocators as L
from dy.anti_detection import HumanSleep

logger = logging.getLogger(__name__)


def _now_str() -> str:
    """当前时间字符串，用于 action_event 时间戳（与 task_runner._now_str 对齐）。"""
    return datetime.datetime.now().strftime("%H:%M:%S")


class Mode3Handler:
    """模式3：自定义评论截流处理器。

    设计要点：
        1. 代码绝对复用：打开评论区直接调用 OpenCommentSectionAction，
           发送主评论直接调用 PostCommentAction，禁止重写。
        2. 数据防重与污染：processed_user_ids 在 execute() 入口处重置为空 set，
           同屏多回复循环中不会对同一意向客户重复发送楼中楼回复。
        3. 无损回弹机制：楼中楼循环结束后调用 _close_comment_section 关闭面板，
           使界面安全回弹至视频播放区；返回后由 _video_loop 触发 d.swipe()
           下滑切换到下一个视频，重置模式三的单片状态。
    """

    # 楼中楼回复单条最大重试次数
    FLOOR_REPLY_MAX_RETRY = 3
    # 滚动审查最大滑动次数（防止无限滑动）
    MAX_SCROLL_ROUNDS = 30
    # 滑动后内容稳定等待秒数
    SCROLL_SETTLE_SEC = 1.2

    def __init__(self, task_flow):
        """注入 TikTokTaskFlow 实例，复用其 runner / anti / db / 状态机。"""
        self.tf = task_flow
        # 注意：不缓存 self.d，改为 @property 动态获取，
        # 确保 BaseAction 重连设备后 handler 能立即用到新的 u2_device 实例。
        self.config = task_flow.config
        self.db = task_flow.db
        self.anti = task_flow.anti

        # 运行时去重集合：每个视频独立重置
        self.processed_user_ids: Set[str] = set()
        # 已处理的评论文本去重键（避免滑动后同一评论重复识别）
        self._processed_comment_keys: Set[str] = set()
        # 本视频已发送楼中楼回复数（命中关键词并回复成功才递增）
        self.replied_count: int = 0
        # 本视频已扫描的评论总数（意向识别总数：每评估一条评论就 +1，不论是否命中）
        # 这是 max_intent_count 阈值的对齐计数器
        self.scanned_count: int = 0

    @property
    def d(self):
        """动态获取最新设备实例（重连后自动跟随 task_flow.runner.device）。"""
        return self.tf.runner.device

    # ============================================================
    # 对外主入口
    # ============================================================
    def execute(self, video_id: str, video_title: str,
                video_started_at: float) -> dict:
        """执行模式3 完整链路。

        返回 dict：
            {
                "main_comment_sent": bool,   # 主评论是否发送成功
                "floor_reply_sent": int,     # 楼中楼回复成功条数（命中关键词并回复成功）
                "intent_users": int,         # 命中意向客户数（含回复失败）
                "scanned_count": int,        # 已扫描评论总数（意向识别总数）
                "recovered": bool,           # 最终是否回弹至视频页
            }
        """
        # ===== 重置单片状态（核心铁律：每个视频独立） =====
        self.processed_user_ids = set()
        self._processed_comment_keys = set()
        self.replied_count = 0
        self.scanned_count = 0

        # ===== 时间预算：模式3 独立双限熔断 =====
        # 1. 硬上限（绝对）：video_started_at + max_seconds_per_video
        #    用于异常兜底（例如卡死、UI 无响应），默认 90s，模式3 可放宽到 600s
        # 2. 软上限（审查阶段专属）：从"开始滚动审查时刻"起算 + mode3_review_timeout_seconds
        #    默认 300s，让上游消耗（搜索→视频→打开评论区→发主评）不挤压审查阶段
        # 两限任一触发即停止扫描。软上限在 _scroll_review_loop 入口动态计算。
        interaction_cfg = self.config.get('interaction', {}) or {}
        max_intent_count = int(interaction_cfg.get('mode3_max_intent_count', 100) or 100)
        mode3_review_timeout = int(interaction_cfg.get(
            'mode3_review_timeout_seconds', 300) or 300)

        # 硬上限：放宽到 max(600, review_timeout * 2 + 120)，确保审查阶段不会被硬限误杀
        hard_max_seconds = max(600, mode3_review_timeout * 2 + 120)
        crawler_max_seconds = float(self.config.get('crawler', {})
                                    .get('max_seconds_per_video', 90))
        # 取配置值与放宽值的较大者，避免模式3 被默认 90s 误杀
        effective_hard_max = max(crawler_max_seconds, hard_max_seconds)
        hard_deadline_ts = ((video_started_at + effective_hard_max)
                            if video_started_at else None)

        result = {
            "main_comment_sent": False,
            "floor_reply_sent": 0,
            "intent_users": 0,
            "scanned_count": 0,
            "recovered": False,
        }

        # 读取并校验配置
        main_comments: List[str] = list(interaction_cfg.get('mode3_main_comments', []) or [])
        keywords: List[str] = list(interaction_cfg.get('mode3_keywords', []) or [])
        reply_pool: List[str] = list(interaction_cfg.get('mode3_reply_pool', []) or [])

        if not main_comments:
            logger.warning("[Mode3] 未配置自定义主评论，跳过模式3 链路")
            self.tf.db.update_video_detail(video_id, action_event={
                "t": _now_str(),
                "phase": "M3.0", "msg": "跳过(未配置主评论)",
            })
            return result
        if not keywords:
            logger.warning("[Mode3] 未配置意向关键词，跳过模式3 链路")
            self.tf.db.update_video_detail(video_id, action_event={
                "t": _now_str(),
                "phase": "M3.0", "msg": "跳过(未配置意向关键词)",
            })
            return result
        if not reply_pool:
            logger.warning("[Mode3] 未配置楼中楼回复池，跳过模式3 链路")
            self.tf.db.update_video_detail(video_id, action_event={
                "t": _now_str(),
                "phase": "M3.0", "msg": "跳过(未配置楼中楼回复)",
            })
            return result

        # ===== 步骤1：复用模式2 上游链路 → 打开评论区 =====
        self.tf._check_stop()
        self.tf._report(current_action="模式3：正在打开评论区（复用模式2 链路）")
        opened = self._open_comment_section()
        if not opened:
            logger.warning("[Mode3] 打开评论区失败，跳过本视频模式3 链路")
            self.tf.db.update_video_detail(video_id, action_event={
                "t": _now_str(),
                "phase": "M3.1", "msg": "打开评论区失败",
            })
            # 无损回弹：即使打开失败也要恢复到视频页
            result["recovered"] = self.tf._recover_to_video_page("Mode3-打开失败回弹")
            return result
        self.tf._report(executed_action="评论区已展开")

        # ===== 步骤2：发送自定义主评论 =====
        self.tf._check_stop()
        main_comment = random.choice(main_comments)
        logger.info(f"[Mode3] 📝 自定义主评论：{main_comment}")
        logger.info(f"[Mode3] 💬 正在发送主评论：{main_comment}")
        self.tf._report(
            current_action="模式3：正在发送自定义主评论",
            executed_action=f"主评论话术：{main_comment[:40]}",
        )
        main_sent = self._send_main_comment(main_comment)
        result["main_comment_sent"] = main_sent
        if main_sent:
            # 主评论 → 累加 commented（视频主评论计数），看板"视频主评论"KPI 同步
            self.tf.db.update_interaction(video_id, "comment")
            logger.info(f"[Mode3] ✅ 主评论发送成功：{main_comment}")
            self.tf._report(executed_action=f"主评论已发送：{main_comment[:40]}")
            self.tf.db.update_video_detail(video_id, action_event={
                "t": _now_str(),
                "phase": "M3.2",
                "msg": f"自定义主评论已发送: {main_comment[:30]}",
            })
            # 主评论发送后等待 1.5 秒确保发送成功
            self.tf._interruptible_sleep(1.5)
        else:
            self.tf.db.update_video_detail(video_id, action_event={
                "t": _now_str(),
                "phase": "M3.2", "msg": "自定义主评论发送失败",
            })
            logger.warning("[Mode3] ❌ 主评论发送失败，仍继续楼中楼审查")
            self.tf._report(executed_action="主评论发送失败")

        # ===== 步骤3：意向评论滚动审查大循环 =====
        self.tf._check_stop()
        # 软上限：从"现在"（即开始滚动审查时刻）起算 + mode3_review_timeout
        # 这样上游消耗的时间不挤压审查阶段
        review_deadline_ts = time.time() + mode3_review_timeout
        logger.info(f"[Mode3] 🔍 开始滚动审查意向评论，扫描上限 {max_intent_count} 条，"
                    f"关键词 {len(keywords)} 个，审查阶段超时 {mode3_review_timeout}s")
        self.tf._report(
            current_action=f"模式3：正在检索评论区 [0/{max_intent_count}]",
        )
        floor_count, intent_count = self._scroll_review_loop(
            video_id=video_id,
            keywords=keywords,
            reply_pool=reply_pool,
            max_intent_count=max_intent_count,
            review_deadline_ts=review_deadline_ts,
            hard_deadline_ts=hard_deadline_ts,
        )
        result["floor_reply_sent"] = floor_count
        result["intent_users"] = intent_count
        result["scanned_count"] = self.scanned_count
        logger.info(f"[Mode3] 📊 滚动审查结束：意向识别总数 "
                    f"[{self.scanned_count}/{max_intent_count}]，"
                    f"命中意向客户 ×{intent_count}，楼中楼回复 ×{floor_count}")
        self.tf._report(
            executed_action=(f"模式3 完成：意向识别总数 "
                             f"[{self.scanned_count}/{max_intent_count}]，"
                             f"楼中楼回复 ×{floor_count}"),
        )

        # ===== 步骤4：无损回弹 → 关闭评论区面板 → 触发 d.swipe() =====
        # 精准调用关闭面板动作，使界面安全回弹至视频播放区；
        # d.swipe() 下滑切换由 _video_loop 的 SwipeNextVideoAction 触发，
        # 此处仅负责"无损回弹"。
        self.tf._check_stop()
        self._close_comment_section()
        recovered = self.tf._recover_to_video_page("Mode3-最终回弹", max_back=4)
        result["recovered"] = recovered

        # 重置模式三的单片状态（防御性：即使本视频异常退出，下个视频也干净起步）
        self.processed_user_ids = set()
        self._processed_comment_keys = set()
        self.replied_count = 0
        self.scanned_count = 0

        self.tf.db.update_video_detail(video_id, action_event={
            "t": _now_str(),
            "phase": "M3.4",
            "msg": (f"模式3 完成：主评={'成功' if main_sent else '失败'}"
                    f"，意向识别总数 [{result['scanned_count']}/{max_intent_count}]"
                    f"，命中意向 ×{intent_count}，楼中楼回复 ×{floor_count}"),
        })
        return result

    # ============================================================
    # 步骤1：复用模式2 上游链路 → 打开评论区
    # ============================================================
    def _open_comment_section(self) -> bool:
        """复用 OpenCommentSectionAction（模式2 已成熟链路）打开评论区。

        打开后必须验证评论区容器存在，避免假阳性。
        """
        try:
            opened = self.tf.runner.run_action(OpenCommentSectionAction)
        except InterruptedError:
            raise
        except Exception as exc:
            logger.error(f"[Mode3] 打开评论区异常: {exc}")
            opened = False

        # 关闭可能弹出的视频长按菜单
        self.tf._dismiss_video_context_menu_if_present()

        if not opened:
            # 二次校验：可能 action 返回 False 但评论区实际已打开
            if self._comment_panel_open():
                logger.info("[Mode3] OpenCommentSectionAction 返回 False 但评论区容器已存在，视为成功")
                return True
            return False

        # 验证评论区容器确实存在
        if self._comment_panel_open():
            return True

        # action 返回 True 但容器未检测到：再等待 1 秒确认
        HumanSleep.sleep(custom_range=(0.8, 1.2))
        return self._comment_panel_open()

    def _comment_panel_open(self, timeout: float = 0.5) -> bool:
        """验证评论区面板是否真的打开。"""
        try:
            if self.d(resourceId=L.COMMENT_LIST_CONTAINER).exists(timeout=timeout):
                return True
        except TypeError:
            try:
                if self.d(resourceId=L.COMMENT_LIST_CONTAINER).exists:
                    return True
            except Exception:
                pass
        except Exception:
            pass
        try:
            if self.d(resourceId=L.COMMENT_CARD_CONTAINER_ID).exists(timeout=timeout):
                return True
        except TypeError:
            try:
                if self.d(resourceId=L.COMMENT_CARD_CONTAINER_ID).exists:
                    return True
            except Exception:
                pass
        except Exception:
            pass
        try:
            from dy.actions.commenting import _xpath_exists
            if _xpath_exists(self.d, L.COMMENT_NO_MORE_TEXT, timeout=timeout):
                return True
        except Exception:
            pass
        return False

    # ============================================================
    # 步骤2：发送自定义主评论（复用 PostCommentAction）
    # ============================================================
    def _send_main_comment(self, comment_text: str) -> bool:
        """复用 PostCommentAction 发送自定义主评论。"""
        if not comment_text:
            return False
        try:
            sent = self.tf.runner.run_action(PostCommentAction, comment_text)
            return bool(sent)
        except InterruptedError:
            raise
        except Exception as exc:
            logger.error(f"[Mode3] 发送主评论异常: {exc}")
            # 兜底清理输入框状态
            try:
                _close_comment_input_if_open(self.d, comment_text)
            except Exception:
                pass
            return False

    # ============================================================
    # 步骤3：意向评论滚动审查大循环
    # ============================================================
    def _scroll_review_loop(self, video_id: str, keywords: List[str],
                            reply_pool: List[str], max_intent_count: int,
                            review_deadline_ts: Optional[float],
                            hard_deadline_ts: Optional[float]) -> Tuple[int, int]:
        """滚动审查大循环，直到滑到底部无新评论 或 达到 max_intent_count 扫描上限。

        语义澄清（与用户需求严格对齐）：
            max_intent_count = 意向识别评论总数上限（要扫描多少条评论），
            不是楼中楼回复数上限。
            每评估一条评论（不论是否命中关键词）scanned_count 都 +1，
            当 scanned_count 达到上限 或 滑到评论区底部 时退出。
            其中命中关键词的评论才发送楼中楼回复（replied_count）。

            举例：max_intent_count=100，评论区共 80 条
              → 扫描 80 条（不足 100 有多少扫多少），scanned_count=80
              → 其中 15 条命中关键词，回复 15 条楼中楼，replied_count=15
              → 进度显示 [80/100]

        时间预算（双限熔断）：
            review_deadline_ts：软上限，从"开始滚动审查时刻"起算 + mode3_review_timeout
                                （默认 300s），保护审查阶段不被上游消耗挤压
            hard_deadline_ts：硬上限，video_started_at + 放宽后的 max_seconds_per_video
                              （异常兜底，防止 UI 卡死等极端情况无限循环）

        返回 (楼中楼回复成功数, 命中意向客户数)。
        """
        scroll_rounds = 0
        floor_sent = 0
        intent_hit = 0
        prev_screen_signature = ""

        while scroll_rounds < self.MAX_SCROLL_ROUNDS:
            self.tf._check_stop()

            # 双限熔断：软上限（审查阶段专属）+ 硬上限（绝对）
            now = time.time()
            if review_deadline_ts is not None and now > review_deadline_ts:
                logger.warning(
                    f"[Mode3] 滚动审查阶段超时（软上限已耗尽，已审查 {scroll_rounds} 轮），"
                    f"停止扫描 当前意向识别总数为：[{self.scanned_count}/{max_intent_count}]"
                )
                self.tf._report(
                    current_action=(f"模式3：审查阶段超时 "
                                    f"[{self.scanned_count}/{max_intent_count}]"),
                )
                break
            if hard_deadline_ts is not None and now > hard_deadline_ts:
                logger.warning(
                    f"[Mode3] 触发硬上限熔断（异常兜底），停止扫描 "
                    f"当前意向识别总数为：[{self.scanned_count}/{max_intent_count}]"
                )
                self.tf._report(
                    current_action=(f"模式3：硬上限熔断 "
                                    f"[{self.scanned_count}/{max_intent_count}]"),
                )
                break

            # 达到意向识别总数上限：立即 break 退出当前视频的评论区
            if self.scanned_count >= max_intent_count:
                logger.info(f"[Mode3] 已达意向识别总数上限 {max_intent_count}，"
                            f"退出当前视频评论区")
                break

            # ===== 关键日志：当前正在检索评论区 [已扫描/上限] =====
            # 用户测试时在命令行能直观看到进度，例如 [12/100]
            progress_msg = (f"模式3：正在检索评论区 "
                            f"[{self.scanned_count}/{max_intent_count}]")
            logger.info(f"[Mode3] 🔍 当前正在检索评论区 "
                        f"[{self.scanned_count}/{max_intent_count}]，"
                        f"已命中意向 ×{intent_hit}，已回复 ×{floor_sent}")
            self.tf._report(current_action=progress_msg)

            # 子步骤 3.1：抓取当前屏幕可见评论及用户 ID
            comments = self._collect_visible_comments()
            if not comments:
                # 无评论可处理：尝试滑动加载更多
                logger.info(f"[Mode3] 当前屏无可处理评论，尝试滑动加载 "
                            f"[{self.scanned_count}/{max_intent_count}]")
                moved = self._swipe_up_comments()
                if not moved:
                    logger.warning("[Mode3] 滑动失败，退出审查循环")
                    break
                scroll_rounds += 1
                self.tf._interruptible_sleep(self.SCROLL_SETTLE_SEC)
                continue

            # 屏幕签名去重：滑动后若评论集合未变化视为"滑到底部再无新评论"
            current_signature = self._screen_signature(comments)
            if current_signature == prev_screen_signature:
                logger.info(f"[Mode3] 滑动后评论集合未变化，判定为已到底部无新评论 "
                            f"当前意向识别总数为：[{self.scanned_count}/{max_intent_count}]")
                break
            prev_screen_signature = current_signature

            # 子步骤 3.2 + 3.3：遍历当前屏评论，命中关键词则发送楼中楼回复
            for comment_node, comment_text, user_id in comments:
                self.tf._check_stop()

                # ===== 核心：每评估一条评论，scanned_count 都 +1 =====
                # 不论是否命中关键词，都计入"意向识别总数"
                self.scanned_count += 1

                # 阈值熔断（内层循环也要检查，达到扫描上限立即停止）
                if self.scanned_count >= max_intent_count:
                    logger.info(f"[Mode3] 内层循环检测到已达扫描上限 "
                                f"{max_intent_count}，当前意向识别总数为："
                                f"[{self.scanned_count}/{max_intent_count}]，break")
                    self.tf._report(
                        current_action=(f"模式3：已达扫描上限 "
                                        f"[{self.scanned_count}/{max_intent_count}]"),
                    )
                    break

                # 双限熔断（内层循环也要检查）
                _now_inner = time.time()
                _soft_exceeded = (review_deadline_ts is not None
                                  and _now_inner > review_deadline_ts)
                _hard_exceeded = (hard_deadline_ts is not None
                                  and _now_inner > hard_deadline_ts)
                if _soft_exceeded or _hard_exceeded:
                    logger.warning(f"[Mode3] 内层循环超时，break "
                                   f"当前意向识别总数为："
                                   f"[{self.scanned_count}/{max_intent_count}]")
                    break

                # 命中条件：关键词包含匹配 + 用户未处理过
                hit = any(kw in comment_text for kw in keywords)
                if not hit:
                    # 未命中关键词：仅记录扫描进度，不发回复
                    logger.debug(f"[Mode3] 扫描评论 [{self.scanned_count}/"
                                 f"{max_intent_count}] 未命中：{comment_text[:30]}")
                    continue
                if user_id and user_id in self.processed_user_ids:
                    logger.debug(f"[Mode3] 用户 {user_id} 已处理过，跳过 "
                                 f"[{self.scanned_count}/{max_intent_count}]")
                    continue

                # ===== 关键日志：识别出意向客户 + 命中关键词 =====
                matched_kw = next((kw for kw in keywords if kw in comment_text), "")
                logger.info(f"[Mode3] 🎯 识别出意向客户：{comment_text} "
                            f"(user={user_id or 'unknown'}, 关键词='{matched_kw}') "
                            f"当前意向识别总数为：[{self.scanned_count}/{max_intent_count}]")
                self.tf._report(
                    current_action=f"模式3：识别出意向客户：{comment_text[:30]} "
                                   f"[{self.scanned_count}/{max_intent_count}]",
                    executed_action=f"意向客户：{comment_text[:40]}",
                )
                intent_hit += 1

                # 子步骤 3.3：发送楼中楼回复（随机抽取一条）
                reply_text = random.choice(reply_pool)
                # ===== 关键日志：正在回复意向客户 + 使用的话术 =====
                logger.info(f"[Mode3] 💬 正在回复意向客户：{reply_text} "
                            f"(→ 评论：{comment_text[:30]})")
                self.tf._report(
                    current_action=f"模式3：正在回复意向客户：{reply_text[:30]}",
                )
                sent_ok = self._send_floor_reply(comment_node, comment_text, reply_text)

                # 无论成功失败都标记 user_id，避免失败后重复尝试同一用户
                if user_id:
                    self.processed_user_ids.add(user_id)
                # 评论文本去重键也加入（即使无 user_id 也不重复识别）
                self._processed_comment_keys.add(self._comment_key(user_id, comment_text))

                if sent_ok:
                    floor_sent += 1
                    self.replied_count += 1
                    # 楼中楼回复 → 累加 lead_sent + 写入 intent_comment/lead_reply 文本
                    # 看板"楼中楼回复"KPI = SUM(lead_sent) 同步增长
                    # 看板"意向评论"列 = intent_comment 文本
                    # 看板"楼中楼回复"列 = lead_reply 文本
                    self.tf.db.increment_lead_sent(
                        video_id,
                        intent_comment=comment_text,
                        lead_reply=reply_text,
                    )
                    self.tf.db.update_video_detail(video_id, action_event={
                        "t": _now_str(),
                        "phase": "M3.3",
                        "msg": (f"楼中楼回复已发送: {reply_text[:30]}"
                                f" -> {comment_text[:20]}"),
                    })
                    logger.info(f"[Mode3] ✅ 楼中楼回复成功 "
                                f"当前意向识别总数为：[{self.scanned_count}/{max_intent_count}]，"
                                f"累计回复 ×{self.replied_count}：{reply_text}")
                    self.tf._report(
                        executed_action=(f"楼中楼回复成功 "
                                         f"[{self.scanned_count}/{max_intent_count}]："
                                         f"{reply_text[:30]}"),
                    )
                else:
                    self.tf.db.update_video_detail(video_id, action_event={
                        "t": _now_str(),
                        "phase": "M3.3",
                        "msg": f"楼中楼回复失败: {reply_text[:30]}",
                    })
                    logger.warning(f"[Mode3] ❌ 楼中楼回复失败：{reply_text} "
                                   f"当前意向识别总数为："
                                   f"[{self.scanned_count}/{max_intent_count}]")
                    self.tf._report(
                        executed_action=f"楼中楼回复失败：{reply_text[:30]}",
                    )

                # 关闭可能残留的输入框，避免污染下一次发送
                try:
                    _close_comment_input_if_open(self.d, reply_text)
                except Exception:
                    pass
                # 楼中楼回复后评论区自动下滚会遮盖节点，轻滑上移复位
                try:
                    self._scroll_to_reveal_top()
                except Exception:
                    pass
                # 防风控人性化等待
                self.tf._interruptible_sleep(random.uniform(0.8, 1.6))

            # 阈值熔断（外层循环出口再次检查）
            if self.scanned_count >= max_intent_count:
                break

            # 子步骤 3.5：检测"暂时没有更多了" → 滑到底部
            if self._no_more_comments():
                logger.info(f"[Mode3] 检测到'暂时没有更多了'，已滑到底部，退出审查 "
                            f"当前意向识别总数为：[{self.scanned_count}/{max_intent_count}]")
                break

            # 滑动加载下一屏评论
            moved = self._swipe_up_comments()
            if not moved:
                logger.warning("[Mode3] 滑动评论区失败，退出审查循环")
                break
            scroll_rounds += 1
            self.tf._interruptible_sleep(self.SCROLL_SETTLE_SEC)

        return floor_sent, intent_hit

    # ============================================================
    # 步骤4：无损回弹 → 关闭评论区面板
    # ============================================================
    def _close_comment_section(self) -> bool:
        """精准调用关闭面板动作，使界面安全回弹至视频播放区。

        关闭策略：
            1. 先关闭可能残留的评论输入框（避免 press back 误关输入法时连关面板）
            2. 显式 press("back") 关闭评论区面板
            3. 验证评论区容器已消失；失败则重试，最多 3 次
        """
        try:
            _close_comment_input_if_open(self.d)
        except Exception as exc:
            logger.debug(f"[Mode3] 关闭输入框异常(忽略): {exc}")

        for attempt in range(3):
            if not self._comment_panel_open(timeout=0.3):
                logger.info(f"[Mode3] 评论区面板已关闭（第 {attempt + 1} 次检查）")
                return True
            logger.info(f"[Mode3] 尝试关闭评论区面板... ({attempt + 1}/3)")
            try:
                self.d.press("back")
            except Exception as exc:
                logger.warning(f"[Mode3] press back 异常: {exc}")
                return False
            self.tf._interruptible_sleep(0.6)

        closed = not self._comment_panel_open(timeout=0.3)
        if not closed:
            logger.warning("[Mode3] 评论区面板关闭失败，交由上层状态机兜底恢复")
        return closed

    # ============================================================
    # 评论抓取与解析（子步骤 3.1）
    # ============================================================
    def _collect_visible_comments(self) -> List[Tuple[object, str, str]]:
        """抓取当前屏幕可见的所有评论文本及用户 ID。

        返回 [(comment_node, comment_text, user_id), ...]
        - comment_node: uiautomator2 XMLElement，供楼中楼回复点击使用
        - comment_text: 评论文本（已 strip）
        - user_id: 评论者用户名（取不到时为空字符串，去重降级到文本键）

        仅在 k4x 评论卡片容器内查找，避免捕获搜索框/广告位等噪声。
        """
        results: List[Tuple[object, str, str]] = []
        try:
            xpath = (f'//*[@resource-id="{L.COMMENT_CARD_CONTAINER_ID}"]'
                     f'//android.widget.TextView')
            text_nodes = self.d.xpath(xpath).all()
        except Exception:
            text_nodes = []
        if not text_nodes:
            # 兜底：k4x 容器 ID 变动时降级
            try:
                text_nodes = self.d.xpath(L.COMMENT_TEXT_XPATH).all()
            except Exception:
                text_nodes = []

        for node in text_nodes:
            try:
                text = str(node.info.get('text', '') or '').strip()
            except Exception:
                text = ""
            if not text or len(text) < 2:
                continue
            if not self._is_reviewable_comment(text):
                continue
            user_id = self._extract_user_id(node)
            # 评论文本去重（已处理过的不再返回）
            key = self._comment_key(user_id, text)
            if key in self._processed_comment_keys:
                continue
            # 节点必须可见且可用（避免楼中楼回复时点到隐藏元素）
            try:
                if not _is_visible_enabled(node):
                    continue
            except Exception:
                pass
            results.append((node, text, user_id))
        return results

    def _extract_user_id(self, comment_node) -> str:
        """从评论节点反查评论者用户名（同卡片 k4x 内的 title 节点）。

        取不到时返回空字符串，调用方按文本去重降级。
        """
        try:
            elem = getattr(comment_node, 'elem', None)
            hops = 0
            while elem is not None and hops < 6:
                try:
                    if elem.attrib.get('resource-id', '') == L.COMMENT_CARD_CONTAINER_ID:
                        for sub in elem.iter():
                            rid = sub.attrib.get('resource-id', '')
                            if rid.endswith('/title'):
                                return str(sub.attrib.get('text', '') or '').strip()
                        break
                    elem = elem.getparent()
                except Exception:
                    return ""
                hops += 1
        except Exception:
            pass
        return ""

    @staticmethod
    def _is_reviewable_comment(text: str) -> bool:
        """过滤非评论噪声（作者/置顶/操作按钮文本等）。"""
        if not text:
            return False
        clean = str(text).strip()
        if len(clean) < 2:
            return False
        ignored = {"作者", "置顶", "回复", "展开", "查看更多回复",
                   "赞", "分享", "暂时没有更多了"}
        return clean not in ignored

    @staticmethod
    def _comment_key(user_id: str, text: str) -> str:
        """构造评论去重键：优先 (user_id + text)，无 user_id 时回退到纯文本。"""
        if user_id:
            return f"{user_id}|{text}"
        return f"|{text}"

    @staticmethod
    def _screen_signature(comments: List[Tuple[object, str, str]]) -> str:
        """根据当前屏评论的 (user_id, text) 集合构造签名，用于"滑动后是否有新评论"判定。"""
        try:
            return "||".join(sorted(f"{uid}:{txt[:20]}" for _, txt, uid in comments))
        except Exception:
            return ""

    # ============================================================
    # 子步骤 3.3：发送楼中楼回复（CS0→CS5 闭环）
    # ============================================================
    def _send_floor_reply(self, comment_node, comment_text: str,
                          reply_text: str) -> bool:
        """对意向评论发送楼中楼回复。

        闭环步骤：
            CS0 选中态守卫：节点 bounds 必须可获取
            CS1 触发态：坐标点击评论节点 → 必须出现"回复"提示词或 EditText
            CS2 聚焦态：必须验证 EditText 真的出现
            CS3 输入态：必须验证文本真的进入输入框
            CS4/CS5 发送态 + 验证态：由 _send_text_from_focused_input 内部完成
        """
        if not comment_node or not reply_text:
            return False

        # === CS0 选中态守卫 ===
        try:
            bounds = comment_node.info.get('bounds') if comment_node else None
        except Exception:
            bounds = None
        if not bounds:
            logger.warning("[Mode3][CS0] 评论节点无 bounds，跳过楼中楼回复")
            return False

        # === CS1 触发态：坐标点击 + 父容器兜底 ===
        cs1_ok = self._do_cs1_click(comment_node)
        if not cs1_ok:
            # 兜底：尝试点击父容器
            logger.info("[Mode3][CS1] 直接点击失败，尝试点击父容器")
            try:
                parent = comment_node.parent
                if callable(parent):
                    parent = parent()
                if parent is not None:
                    _click_node_center(self.d, parent)
                    self.tf._interruptible_sleep(random.uniform(0.8, 1.5))
                    cs1_ok = self._verify_cs1_reply_ui()
            except Exception as exc:
                logger.debug(f"[Mode3][CS1] 父容器点击异常: {exc}")
        if not cs1_ok:
            logger.warning("[Mode3][CS1] 所有点击方案均未触发回复界面，跳过")
            return False

        # === CS2 聚焦态：必须验证 EditText 真的出现 ===
        edit_text = _find_bottom_edit_text(self.d, timeout=1.2)
        if edit_text is None:
            if not self._focus_reply_input():
                logger.warning("[Mode3][CS2] 未能聚焦楼中楼回复输入框")
                return False

        # === CS3 输入态：必须验证文本真的进入输入框 ===
        if not self._set_text_verified(reply_text):
            logger.warning("[Mode3][CS3] 文本未可靠进入输入框")
            return False

        # === CS4 + CS5 发送态 + 验证态 ===
        return _send_text_from_focused_input(
            self.d, reply_text, "Mode3楼中楼回复",
            stop_check=self.tf._check_stop,
        )

    def _do_cs1_click(self, comment_node) -> bool:
        """CS1 第一步：坐标点击评论节点 + 短按兜底，让"回复"UI 出现。"""
        try:
            _click_node_center(self.d, comment_node)
            self.tf._interruptible_sleep(random.uniform(0.8, 1.5))
        except Exception as exc:
            logger.debug(f"[Mode3][CS1] 坐标点击异常: {exc}")
            return False
        return self._verify_cs1_reply_ui()

    def _verify_cs1_reply_ui(self) -> bool:
        """验证"回复"UI 是否已出现（回复提示词 或 底部 EditText）。"""
        has_reply_hint = False
        try:
            for hint in ("回复", "回复评论", "举报", "不感兴趣"):
                if self.d(text=hint).exists(timeout=0.3):
                    has_reply_hint = True
                    break
        except Exception:
            pass
        has_edit_text = _find_bottom_edit_text(self.d, timeout=0.6) is not None
        return has_reply_hint or has_edit_text

    def _focus_reply_input(self) -> bool:
        """CS2 兜底：点击回复提示词聚焦输入框。"""
        hints = [
            "回复", "回复评论", "善语结善缘", "发条评论",
            L.COMMENT_INPUT_HINT_1, L.COMMENT_INPUT_HINT_2,
            L.COMMENT_INPUT_HINT_3, L.COMMENT_INPUT_HINT_4,
        ]
        for hint in hints:
            try:
                node = self.d(text=hint)
                if node.exists(timeout=0.5):
                    try:
                        node.click()
                    except Exception:
                        continue
                    self.tf._interruptible_sleep(random.uniform(0.5, 1.0))
                    if _find_bottom_edit_text(self.d, timeout=1.0) is not None:
                        return True
            except Exception:
                continue
        return _find_bottom_edit_text(self.d, timeout=1.0) is not None

    def _set_text_verified(self, text: str) -> bool:
        """CS3 守卫：输入文本后必须验证文本真的在框内。"""
        from dy.actions.commenting import _set_text_to_input, _input_still_contains
        edit_text = _find_bottom_edit_text(self.d, timeout=2)
        if not edit_text:
            return False
        if not _set_text_to_input(self.d, edit_text, text):
            return False
        HumanSleep.sleep(custom_range=(0.5, 1.0))
        return _input_still_contains(self.d, text)

    # ============================================================
    # 滑动与状态辅助
    # ============================================================
    def _swipe_up_comments(self) -> bool:
        """人性化滑动评论区（贝塞尔曲线），复用模式2 的滑动逻辑。"""
        try:
            container = self.d(resourceId=L.COMMENT_LIST_CONTAINER)
            if container.exists:
                bounds = container.info['bounds']
                cx = (bounds['left'] + bounds['right']) // 2
                sy = int(bounds['bottom'] * 0.8) + random.randint(-5, 5)
                ey = int(bounds['top'] + (bounds['bottom'] - bounds['top']) * 0.2) \
                    + random.randint(-5, 5)
                self.anti.human_swipe_curve(self.d, cx, sy, cx, ey)
                return True
            else:
                w, h = self.d.window_size()
                self.anti.human_swipe_curve(
                    self.d,
                    w // 2 + random.randint(-10, 10), int(h * 0.7),
                    w // 2 + random.randint(-10, 10), int(h * 0.3),
                )
                return True
        except Exception as exc:
            logger.error(f"[Mode3] 滑动评论区异常: {exc}")
            return False

    def _scroll_to_reveal_top(self, distance_px: int = 250) -> bool:
        """轻量下滑复位：楼中楼回复后评论区因内容插入自动上滚，下滑拉回顶部内容。"""
        try:
            w, h = self.d.window_size()
            sy = int(h * 0.45)
            ey = int(h * 0.45) + distance_px
            if ey > h:
                ey = h - 10
            self.anti.human_swipe_curve(
                self.d,
                w // 2 + random.randint(-20, 20), sy,
                w // 2 + random.randint(-20, 20), ey,
                duration=random.uniform(0.08, 0.14),
            )
            self.tf._interruptible_sleep(random.uniform(0.3, 0.6))
            return True
        except Exception as exc:
            logger.debug(f"[Mode3] 下滑复位异常: {exc}")
            return False

    def _no_more_comments(self) -> bool:
        """检测"暂时没有更多了"标识，判定是否已滑到底部。"""
        try:
            from dy.actions.commenting import _xpath_exists
            if _xpath_exists(self.d, L.COMMENT_NO_MORE_TEXT, timeout=0.3):
                return True
        except Exception:
            pass
        # 兜底：直接 text 匹配
        try:
            if self.d(text="暂时没有更多了").exists(timeout=0.3):
                return True
        except Exception:
            pass
        return False
