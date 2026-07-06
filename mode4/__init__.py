"""模式4：搜索关键词 → 进入视频 → 左滑进作者主页 → 粉丝数判断 → 私信 → 下一个视频。

核心流程（由"模式三前半部分" + "模式一后半部分"拼装）：
    【阶段一·参考模式三前半部分】
        搜索关键词 → 应用筛选（最多点赞/最新发布） → 进入第一个视频 → 视频页就绪
        （该段由 task_runner._video_loop 复用模式三的上游链路完成，
         handler 仅接管视频就绪后的逻辑）
    【阶段二·借鉴模式一后半部分】
        右滑进入作者主页（FollowAuthorAction 内部横滑）
        → 取作者粉丝数 → 按"私信粉丝数阈值"判断是否私信
        → 私信完成/跳过后返回视频页
        → _video_loop 触发 d.swipe() 下滑切换下一个视频，重复阶段二

设计原则：
    1. 代码复用：阶段一复用模式三上游链路（_video_loop），
       阶段二复用模式一的 FollowAuthorAction，禁止重写。
    2. 严禁评论相关调用：模式4 与评论截流链路完全隔离，
       不触发 OpenCommentSectionAction / PostCommentAction 等评论动作。
    3. 独立配置：私信粉丝数阈值使用 mode4_pm_followers_threshold 独立配置，
       不污染模式一的 pm_followers_threshold。
    4. 无损回弹：私信/跳过后精准返回视频页，由 _video_loop 触发下滑切换。
"""
from .handler import Mode4Handler

__all__ = ["Mode4Handler"]
