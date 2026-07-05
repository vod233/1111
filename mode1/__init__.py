"""模式1：作者私信流（关注作者 + 私信作者）。

核心流程：
    搜索关键词 → 进入第一个视频 → 视频页就绪
    → 关注作者（FollowAuthorAction）
    → 私信作者（business_mode=1 隐含启用，依赖 enable_private_message 开关）
    → 无损回弹至视频播放区

设计原则：
    1. 代码绝对复用：搜索关键词 / 进入视频 / 视频页就绪 三段上游链路
       直接复用模式2 中已成熟的 EnterSearchAction / EnterFirstVideoAction，
       由 task_runner._video_loop 负责，handler 仅接管"关注 + 私信"段，
       禁止重写。
    2. 严禁评论相关调用：模式1 与评论截流链路完全隔离，
       不触发 OpenCommentSectionAction / PostCommentAction 等评论动作。
    3. 无损回弹机制：关注/私信结束后精准交由 _video_loop 触发
       SwipeNextVideoAction 下滑切换下一个视频。
"""
from .handler import Mode1Handler

__all__ = ["Mode1Handler"]
