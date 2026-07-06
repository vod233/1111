from pydantic import BaseModel, field_validator
from typing import List

class AppConfig(BaseModel):
    """前端传来的配置表单模型"""
    search_keywords: List[str]
    sort_by: str = "latest"
    max_videos_per_keyword: int = 5
    max_daily_videos: int = 100
    # 智能 回复与授权配置
    zhineng_enabled: bool = True
    zhineng_base_url: str = "https://lcjx.yun/social-zhineng-credit-api"
    zhineng_api_key: str = ""
    zhineng_model: str = "deepseek-v4-flash"
    zhineng_temperature: float = 0.7
    zhineng_max_tokens: int = 120
    zhineng_persona: str = "a_zhen"   # 智能 人格预设：a_zhen(阿珍) | a_qiang(阿强)
    license_key: str = ""
    license_server_url: str = "https://lcjx.yun/social-zhineng-credit-api"
    # 抖音专属
    comments: List[str] = []
    target_keywords: List[str] = []
    reply_texts: List[str] = []
    min_video_stay: int = 3
    max_video_stay: int = 6
    max_comment_swipes: int = 2
    max_zhineng_comment_reviews: int = 20
    intent_keywords: List[str] = []
    keyword_override_zhineng: bool = True   # true 保持旧行为（智能 返回 NO 时仍查自定义关键词）；false 时尊重 智能 判定

    @field_validator("intent_keywords", mode="before")
    @classmethod
    def _coerce_intent_keywords(cls, value):
        """前端其他配置页可能把 GET /config 返回的逗号分隔字符串原样回传，
        这里统一转成 list，避免 Pydantic 校验报 422。"""
        if value is None or value == "":
            return []
        if isinstance(value, str):
            return [k.strip() for k in value.split(",") if k.strip()]
        if isinstance(value, (list, tuple)):
            return [str(k).strip() for k in value if str(k).strip()]
        return [str(value)]

    @field_validator("mode3_main_comments", "mode3_keywords", "mode3_reply_pool",
                     mode="before")
    @classmethod
    def _coerce_mode3_text_pools(cls, value):
        """模式3 的三个多行文本框字段：前端以 list 形式提交，但兼容字符串
        （多行字符串按 \\n 切分；单行字符串视为单元素）。"""
        if value is None or value == "":
            return []
        if isinstance(value, str):
            return [line.strip() for line in value.splitlines() if line.strip()]
        if isinstance(value, (list, tuple)):
            return [str(line).strip() for line in value if str(line).strip()]
        return [str(value)]

    @field_validator("mode3_max_intent_count", mode="before")
    @classmethod
    def _coerce_mode3_max_intent_count(cls, value):
        """单行输入框可能传成字符串，统一转 int；非法值降级为默认 100。"""
        if value is None or value == "":
            return 100
        try:
            v = int(str(value).strip())
            return v if v > 0 else 100
        except (TypeError, ValueError):
            return 100

    @field_validator("mode3_review_timeout_seconds", mode="before")
    @classmethod
    def _coerce_mode3_review_timeout_seconds(cls, value):
        """模式3 审查阶段超时秒数：兼容字符串输入；非法值降级为默认 300。"""
        if value is None or value == "":
            return 300
        try:
            v = int(str(value).strip())
            return v if v > 0 else 300
        except (TypeError, ValueError):
            return 300

    @field_validator("mode4_pm_followers_threshold", mode="before")
    @classmethod
    def _coerce_mode4_pm_followers_threshold(cls, value):
        """模式4 私信粉丝数阈值：兼容字符串输入；非法值降级为默认 1.0。"""
        if value is None or value == "":
            return 1.0
        try:
            v = float(str(value).strip())
            return v if v >= 0 else 1.0
        except (TypeError, ValueError):
            return 1.0
    enable_like: bool = True
    enable_author_follow: bool = True
    enable_video_comment: bool = True
    enable_comment_lead: bool = True
    enable_comment_lead_pm: bool = True
    business_mode: int = 2  # 1=作者私信流, 2=评论区截流
    min_followers_threshold: float = 0
    enable_private_message: bool = True
    pm_followers_threshold: float = 1
    pm_message_list: List[str] = []
    lead_pm_message_list: List[str] = []
    # === 模式3：自定义评论截流（自定义主评论 + 意向识别 + 自定义楼中楼回复） ===
    mode3_main_comments: List[str] = []      # 自定义主评论池（执行时随机抽取一条）
    mode3_keywords: List[str] = []           # 意向关键词池（包含匹配）
    mode3_reply_pool: List[str] = []         # 楼中楼回复池（执行时随机抽取一条）
    mode3_max_intent_count: int = 100         # 单视频意向识别评论总数上限（扫描多少条评论）
    mode3_review_timeout_seconds: int = 300   # 单视频滚动审查阶段超时秒数（独立预算，从滚动审查开始起算）
    # === 模式4：搜索→视频→作者主页→粉丝数判断→私信（模式三前半 + 模式一后半，不关注） ===
    mode4_pm_followers_threshold: float = 1.0   # 私信粉丝数阈值（单位：万），作者粉丝数≥该值才私信
    # 夜间静默时段总开关：开启后 23:00-07:00 启动任务会等待到早晨，关闭后任意时段可直接启动
    night_mode_enabled: bool = True
    # 概率决策（防风控）总开关：关闭时每个视频都执行所有已开启功能；开启后按概率随机执行部分互动
    enable_anti_detection_probability: bool = False
    # 极速测试模式（临时调试用）：开启后跳过 HumanSleep/BehaviorRandomizer/InteractionProbability，最高效率跑通功能链路
    turbo_test_mode: bool = False

class DeviceConnectRequest(BaseModel):
    """连接新设备请求"""
    ip_port: str

class DevicePairRequest(BaseModel):
    """配对新设备请求"""
    ip_port: str
    code: str

class TaskStartRequest(BaseModel):
    """启动任务时的请求参数"""
    devices: List[str]  # 用户勾选的要执行任务的设备序列号列表
    platform: str = "douyin"  # 目标平台

class LicenseVerifyRequest(BaseModel):
    """授权码验证请求"""
    license_key: str = ""
    license_server_url: str = "https://lcjx.yun/social-zhineng-credit-api"
    device_id: str = ""

class AuthRegisterRequest(BaseModel):
    """账号注册请求"""
    email: str
    password: str
    device_fingerprint: str = ""
    hostname: str = ""
    os_name: str = ""
    mac_address: str = ""

class AuthLoginRequest(BaseModel):
    """账号登录请求"""
    email: str
    password: str
    device_fingerprint: str = ""
    hostname: str = ""
    os_name: str = ""
    mac_address: str = ""

class DeviceHeartbeatRequest(BaseModel):
    """设备心跳请求"""
    token: str = ""
    device_fingerprint: str = ""

class DeviceStatusRequest(BaseModel):
    """设备状态查询"""
    device_fingerprint: str = ""

class TaskResponse(BaseModel):
    """通用的响应格式"""
    success: bool
    message: str
    data: dict = {}
