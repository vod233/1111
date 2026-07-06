"""模式5：智能深度挖掘客户（智能评论 + 智能意向识别 + 楼中楼回复 + 同步私信）。

核心流程：
    搜索关键词 → 进入第一个视频 → 打开评论区
    → 智能生成主评论（阿强/阿珍身份）
    → 滚动审查评论大循环（智能意向识别 + 双天花板控制）
    → 识别到意向客户 → 楼中楼智能回复 + 同步发送私信
    → 关闭评论区面板（无损回弹至视频播放区）
    → d.swipe() 下滑切换下一个视频，重置单片状态

设计原则：
    1. 代码绝对复用：搜索关键词 / 进入视频 / 打开评论区 三段上游链路
       直接复用模式2/3 中已成熟的 EnterSearchAction / EnterFirstVideoAction /
       OpenCommentSectionAction，禁止重写。
    2. 智能驱动：主评论用 reply_agent.generate_reply() 生成，意向识别用
       reply_agent.is_intent_comment() 判定，楼中楼回复用 reply_agent.generate_lead_reply() 生成。
    3. 双天花板控制：最大向下滑动次数 + 每个视频最多识别意向数，防止无限循环。
    4. 精准截流：识别到一个意向客户，立即触发楼中楼回复 + 同步私信，然后继续循环。
    5. 数据防重与污染：processed_user_ids 运行时去重集合，保证同屏多回复
       循环中不会对同一意向客户重复发送。
    6. 无损回弹机制：楼中楼循环结束后精准调用关闭面板动作，使界面安全
       回弹至视频播放区，并触发 d.swipe() 下滑切换到下一个视频，重置
       模式五的单片状态。
"""
from .handler import Mode5Handler

__all__ = ["Mode5Handler"]
