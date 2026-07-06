"""模式4 核心业务逻辑：搜索 → 进入视频 → 作者主页 → 粉丝数判断 → 私信。

【拼装说明】
    阶段一（参考模式三前半部分）：
        打开抖音 → 点击搜索框 → 输入关键词 → 应用筛选（最多点赞/最新发布）
        → 点击第一个视频 → 视频页就绪
        该段由 task_runner._video_loop 复用模式三上游链路完成
        （EnterSearchAction / ApplyFiltersAction / EnterFirstVideoAction），
        handler 仅接管"视频页就绪后"的逻辑，禁止重写上游链路。

    阶段二（借鉴模式一后半部分，剥离关注）：
        右滑进入作者主页 → 取粉丝数 → 按私信粉丝数阈值判断 → 私信/跳过
        → 返回视频页 → 下滑切换下一个视频 → 重复阶段二
        该段借鉴模式一 FollowAuthorAction 的滑动/粉丝数提取/私信/返回逻辑，
        但【不执行关注】——模式4 仅判断粉丝数后决定是否私信，与关注功能完全隔离。

调用契约：
    handler = Mode4Handler(task_flow)
    handler.execute(video_id, video_title, video_started_at)

上游链路（阶段一）由 task_runner._video_loop 负责，handler 仅接管
"阶段二：右滑进主页 → 粉丝数判断 → 私信 → 返回"段；
结束后由 _video_loop 调用 SwipeNextVideoAction 触发 d.swipe() 切换视频。

严禁：关注动作、评论相关调用。模式4 与关注链路、评论截流链路完全隔离。

首页流逃逸检测：复用全局 task_runner._is_home_feed_page（加固2 已统一严格规则，
tabs≥1 + 返回箭头判断），handler 不再维护独立的检测逻辑，避免与全局规则不一致。
"""
from __future__ import annotations

import datetime
import logging
import random

# ============================================================
# 顶部配置区（方便后续修改）
# ============================================================

# === 文件保存路径 ===
# 模式4 代码独立存放路径（仅供日志/文档参考，运行时由 task_runner 加载）
MODE4_MODULE_PATH = r"D:\BUG\shangxian--24-\mode4"

# === 私信粉丝数阈值（单位：万）===
# 默认值：1 万粉丝。作者粉丝数 >= 该阈值才发送私信，否则跳过。
# 运行时优先读取 config['interaction']['mode4_pm_followers_threshold']，
# 配置缺失时回退到此处默认值。
DEFAULT_MODE4_PM_FOLLOWERS_THRESHOLD = 1.0

# === 坐标/元素定位器 ===
# 右滑进入作者主页的起止点比例（借鉴模式一 FollowAuthorAction 内部坐标）
# 这里仅作记录，实际滑动由 Mode4AuthorPmAction 内部完成。
SWIPE_TO_AUTHOR_START_X_RATIO = 0.72   # 起点X（屏幕宽度比例）
SWIPE_TO_AUTHOR_END_X_RATIO = 0.10     # 终点X（屏幕宽度比例）
SWIPE_TO_AUTHOR_Y_RATIO = 0.50         # Y轴（屏幕高度比例）

# 首页流逃逸检测复用全局 task_runner._is_home_feed_page（加固2 已统一严格规则）
# 不再在此处维护 HOME_TAB_KEYWORDS，避免与全局规则不一致。

# ============================================================

# 借鉴模式一：复用已成熟的动作类（代码绝对复用）
from dy.actions.interaction import FollowAuthorAction

logger = logging.getLogger(__name__)


def _now_str() -> str:
    """当前时间字符串，用于 action_event 时间戳（与 task_runner._now_str 对齐）。"""
    return datetime.datetime.now().strftime("%H:%M:%S")


# ============================================================
# 模式4 专属 Action：右滑进主页 → 取粉丝数 → 私信 → 返回（不关注）
# 借鉴模式一 FollowAuthorAction，重写 execute() 跳过关注步骤
# ============================================================
class Mode4AuthorPmAction(FollowAuthorAction):
    """模式4 专属动作：右滑进作者主页 → 取粉丝数 → 按阈值私信 → 返回视频页。

    借鉴模式一 FollowAuthorAction 的滑动/粉丝数提取/私信发送/返回逻辑，
    但【不执行关注】——模式4 仅判断粉丝数后决定是否私信，与关注功能完全隔离。

    通过 run_action 调用，享受 BaseAction 的硬超时/重连保护。
    """

    def execute(self):
        """执行模式4 阶段二：右滑进主页 → 取粉丝数 → 私信 → 返回（不关注）。

        借鉴模式一 FollowAuthorAction.execute()，剥离关注步骤。
        """
        # ===== 步骤1：右滑进入作者主页（借鉴模式一） =====
        w, h = self.d.window_size()
        sx = int(w * SWIPE_TO_AUTHOR_START_X_RATIO) + random.randint(-10, 10)
        sy = int(h * SWIPE_TO_AUTHOR_Y_RATIO) + random.randint(-10, 10)
        ex = int(w * SWIPE_TO_AUTHOR_END_X_RATIO) + random.randint(-10, 10)
        ey = int(h * SWIPE_TO_AUTHOR_Y_RATIO) + random.randint(-10, 10)
        self.human_swipe_curve(sx, sy, ex, ey, duration=random.uniform(0.10, 0.16))
        self.human_sleep('slow')

        # ===== 步骤2：获取作者粉丝数量（借鉴模式一 _extract_follower_count） =====
        follower_count = self._extract_follower_count()
        logger.info(f"[Mode4] 作者粉丝数: {follower_count if follower_count else '未知'}")

        # ===== 步骤3：模式4 不关注，跳过关注步骤 =====
        # （与模式一的核心差异：完全不触发关注按钮点击）

        # ===== 步骤4：按 mode4_pm_followers_threshold 阈值判断是否私信 =====
        pm_threshold = self._get_mode4_pm_threshold()
        should_pm = True
        if pm_threshold > 0:
            if follower_count is None:
                # 借鉴模式一：粉丝数提取失败时降级处理，继续私信
                logger.warning(
                    f"[Mode4] 作者粉丝数提取失败（私信阈值 {pm_threshold}），降级策略：继续私信")
            elif follower_count < pm_threshold:
                logger.info(
                    f"[Mode4] 作者粉丝数({follower_count})低于私信阈值({pm_threshold})，跳过私信")
                should_pm = False

        # ===== 步骤5：发送私信（借鉴模式一 _send_private_message） =====
        private_message_sent = False
        if should_pm:
            # 获取私信话术列表（借鉴模式一）
            message_list = self.config.get('interaction', {}).get('pm_message_list', [])
            if not message_list:
                logger.warning("[Mode4] 私信话术词库为空，无法发送私信")
            else:
                message = random.choice(message_list)
                logger.info(f"[Mode4] 准备发送私信: {message}")
                try:
                    private_message_sent = self._send_private_message(message)
                except Exception as e:
                    logger.error(f"[Mode4] 发送私信失败: {e}")
                    private_message_sent = False

        # ===== 步骤6：返回视频页（借鉴模式一 _return_to_video_page） =====
        returned_to_video = self._return_to_video_page()
        return {
            "followed": False,  # 模式4 不关注，固定为 False
            "private_message_sent": private_message_sent,
            "follower_count": follower_count,
            "returned_to_video": returned_to_video,
        }

    def _get_mode4_pm_threshold(self) -> float:
        """获取模式4 专属私信粉丝数阈值（单位：万）。

        优先级：config['interaction']['mode4_pm_followers_threshold']
                → 顶部 DEFAULT_MODE4_PM_FOLLOWERS_THRESHOLD
        """
        try:
            val = self.config.get('interaction', {}).get(
                'mode4_pm_followers_threshold')
            if val is None or val == "":
                return DEFAULT_MODE4_PM_FOLLOWERS_THRESHOLD
            return float(val)
        except (TypeError, ValueError):
            return DEFAULT_MODE4_PM_FOLLOWERS_THRESHOLD


class Mode4Handler:
    """模式4：搜索 → 视频 → 作者主页 → 粉丝数判断 → 私信 处理器。

    设计要点：
        1. 阶段一参考模式三：上游"搜索→筛选→进入视频"链路由 _video_loop 复用
           模式三上游链路完成，handler 不重写。
        2. 阶段二借鉴模式一（剥离关注）：右滑进主页 + 粉丝数判断 + 私信
           通过 Mode4AuthorPmAction（继承 FollowAuthorAction，重写 execute 跳过关注）
           实现，禁止触发关注按钮。
        3. 独立配置：私信粉丝数阈值使用 mode4_pm_followers_threshold，
           不污染模式一的 pm_followers_threshold。
        4. 严禁关注/评论相关调用：模式4 与关注链路、评论截流链路完全隔离。
        5. 无损回弹：私信/跳过后由 _video_loop 触发 d.swipe() 下滑切换。
        6. 首页流逃逸检测复用全局 task_runner._is_home_feed_page（加固2 已统一严格规则）。
    """

    def __init__(self, task_flow):
        """注入 TikTokTaskFlow 实例，复用其 runner / anti / db / 状态机。"""
        self.tf = task_flow
        self.config = task_flow.config
        self.db = task_flow.db
        self.anti = task_flow.anti

    @property
    def d(self):
        """动态获取最新设备实例（重连后自动跟随 task_flow.runner.device）。"""
        return self.tf.runner.device

    # ============================================================
    # 对外主入口
    # ============================================================
    def execute(self, video_id: str, video_title: str,
                video_started_at: float) -> dict:
        """执行模式4 完整链路：右滑进作者主页 + 粉丝数判断 + 私信（不关注）。

        阶段一（参考模式三前半部分）已由上游 _video_loop 完成：
            搜索关键词 → 应用筛选 → 进入第一个视频 → 视频页就绪
        本方法仅执行阶段二（借鉴模式一后半部分，剥离关注）：
            右滑进主页 → 取粉丝数 → 按阈值判断 → 私信 → 返回视频页

        返回 dict：
            {
                "followed": bool,             # 固定为 False（模式4 不关注）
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

        # ===== 阶段一已由上游完成，此处仅做就绪确认 =====

        # ===== 首页流逃逸检测（复用全局 _is_home_feed_page，加固2 已统一严格规则） =====
        if self.tf._is_home_feed_page():
            logger.warning("模式4 检测到首页推荐流逃逸，重新进入关键词搜索")
            self.db.update_video_detail(video_id, action_event={
                "t": _now_str(), "phase": "M4.2", "msg": "首页流逃逸，重新搜索",
            })
            self.tf._reset_and_reenter_video_flow("模式4-首页流逃逸")
            result["skipped"] = True
            result["skip_reason"] = "首页流逃逸"
            return result

        # ===== 视频页就绪确认（参照模式三的闭环逻辑） =====
        self.tf._check_stop()
        if not self.tf._recover_to_video_page("Mode4-执行前确认视频页"):
            logger.warning("[Mode4] 执行前无法确认视频页，尝试重置并重进视频流")
            self.db.update_video_detail(video_id, action_event={
                "t": _now_str(), "phase": "M4.2", "msg": "视频页未就绪，尝试重进",
            })
            if not self.tf._reset_and_reenter_video_flow("Mode4-视频页未就绪"):
                logger.error("[Mode4] 重置并重进视频流失败，跳过本视频")
                self.db.update_video_detail(video_id, action_event={
                    "t": _now_str(), "phase": "M4.2", "msg": "重进视频流失败",
                })
                result["skipped"] = True
                result["skip_reason"] = "视频页未就绪"
                return result

        # ===== 步骤0：单视频硬超时熔断 =====
        if self.tf._video_processing_timed_out(video_started_at):
            logger.warning("视频处理超时，跳过模式4 作者私信流")
            self.db.update_video_detail(video_id, action_event={
                "t": _now_str(), "phase": "M4.2", "msg": "跳过(超时)",
            })
            result["skipped"] = True
            result["skip_reason"] = "超时"
            return result

        # ===== 阶段二·步骤1：私信功能开关校验 =====
        # business_mode=4 隐含启用私信，不依赖 enable_author_follow / enable_private_message
        business_mode = self.config.get('interaction', {}).get('business_mode')
        if business_mode == 4:
            logger.info("business_mode=4 隐含启用模式4 私信链路（不关注）")

        # ===== 步骤2：私信限额 / 概率决策 =====
        self.tf._check_stop()
        if not self.anti.can_do('private_message') or not self.tf._probability_allows('private_message'):
            logger.info("限额/概率决策: 跳过私信")
            self.db.update_video_detail(video_id, action_event={
                "t": _now_str(), "phase": "M4.2",
                "msg": "跳过私信(限额/概率)",
            })
            self.tf._interruptible_sleep(random.uniform(1.0, 2.5))
            result["skipped"] = True
            result["skip_reason"] = "限额/概率"
            return result

        # ===== 阶段二·步骤3：右滑进入作者主页 + 粉丝数判断 + 私信（借鉴模式一，剥离关注） =====
        # 通过 Mode4AuthorPmAction（继承 FollowAuthorAction，重写 execute 跳过关注）
        # 实现完整的"右滑进主页 → 取粉丝数 → 按阈值私信 → 返回视频页"链路。
        self.tf._report(current_action="模式4：右滑进入作者主页（不关注，仅私信）")
        logger.info("【模式4·阶段二】右滑进入作者主页（借鉴模式一，剥离关注）")
        stable, action_result = self.tf._run_feature_safely(
            "作者主页/私信(模式4)",
            lambda: self.tf.runner.run_action(
                Mode4AuthorPmAction,
                private_message_allowed=True,
            ),
        )

        # ===== 步骤3结果解析：粉丝数 + 私信结果 =====
        if isinstance(action_result, dict):
            follower_count = action_result.get("follower_count") or ""
            if follower_count:
                pm_threshold = float(self.config.get('interaction', {}).get(
                    'mode4_pm_followers_threshold',
                    DEFAULT_MODE4_PM_FOLLOWERS_THRESHOLD))
                logger.info(f"【模式4·阶段二】作者粉丝数={follower_count}，"
                            f"私信阈值={pm_threshold}万")
                self.db.update_video_detail(
                    video_id, follower_count=str(follower_count),
                )
                result["follower_count"] = str(follower_count)
            if action_result.get("private_message_sent"):
                self.db.update_interaction(video_id, "private_message")
                self.tf._report(executed_action="模式4: 私信发送成功")
                logger.info("【模式4·阶段二】已根据粉丝数阈值发送私信")
                self.db.update_video_detail(
                    video_id, pm_sent=1,
                    action_event={
                        "t": _now_str(), "phase": "M4.2",
                        "msg": "私信发送成功",
                    },
                )
                result["private_message_sent"] = True
            else:
                self.db.update_video_detail(video_id, action_event={
                    "t": _now_str(), "phase": "M4.2",
                    "msg": "未发送私信(粉丝数不达标或发送失败)",
                })

        if not stable:
            self.db.update_video_detail(video_id, action_event={
                "t": _now_str(), "phase": "M4.2",
                "msg": "私信失败(页面不稳定)",
            })

        self.tf._interruptible_sleep(random.uniform(1.0, 2.5))
        return result
