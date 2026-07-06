import logging
import yaml
import os
from .core.device_mgr import ScoutControllerHybrid
from .core.app_mgr import TikTokManager

# 导入所有具体的 Action
from .actions.navigation import (
    EnsureHomeAction, EnterSearchAction, ApplyFiltersAction,
    EnterFirstVideoAction, SwipeNextVideoAction, ResetToSearchAction
)
from .actions.interaction import (
    DoubleClickLikeAction, FollowAuthorAction, GetCurrentVideoLinkAction
)
from .actions.commenting import (
    PostCommentAction, OpenCommentSectionAction, ProcessCommentSectionAction
)

logger = logging.getLogger(__name__)


def _load_yaml_file(path):
    if not path or not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            return yaml.safe_load(f) or {}
    except Exception as exc:
        logger.warning(f"读取配置文件失败 {path}: {exc}")
        return {}

class ScoutTaskRunner:
    """
    核心调度中心（任务执行器）
    负责串联起「设备连接」、「APP 生命周期管理」以及「具体动作执行」三部分
    作为整个业务的主入口使用
    """
    def __init__(self, serial=None, config_path=None):
        logger.info("初始化任务调度中心...")
        
        # 0. 读取配置
        primary_config = _load_yaml_file(config_path)
        config_dir = os.path.dirname(config_path) if config_path else os.path.join(
            os.path.dirname(__file__), "config"
        )
        user_config = _load_yaml_file(os.path.join(config_dir, "user_settings.yaml"))
        api_config = _load_yaml_file(os.path.join(config_dir, "api_settings.yaml"))

        self.config = dict(primary_config)

        search_config = user_config.get("search") or primary_config.get("search") or api_config.get("search")
        crawler_config = user_config.get("crawler") or primary_config.get("crawler") or api_config.get("crawler")
        zhineng_reply_config = api_config.get("zhineng_reply") or primary_config.get("zhineng_reply") or user_config.get("zhineng_reply")

        if search_config:
            self.config["search"] = search_config
        if crawler_config:
            self.config["crawler"] = crawler_config
        if zhineng_reply_config:
            self.config["zhineng_reply"] = zhineng_reply_config

        # 1. 设备连接层
        self.controller = ScoutControllerHybrid(serial=serial)
        self.device = self.controller.d
        
        # 2. 应用管理层
        self.app_mgr = TikTokManager(self.device)
        
        # 检查设备健康度
        if not self.controller.check_status():
            raise RuntimeError("设备通讯通道异常，无法初始化调度中心。请检查连接状态。")
            
        logger.info("设备通讯正常，引擎挂载完毕。")

    def reconnect_device(self):
        """设备重连入口，供 BaseAction 超时回调使用。

        重连成功后：
        - self.device 更新为新 u2 实例
        - self.app_mgr 重建（持有新 d 引用）
        - 返回新的 u2_device，调用方用于同步更新 action 内部引用
        """
        logger.warning("调度中心触发设备重连...")
        try:
            new_d = self.controller.reconnect(max_retry=3)
            if new_d is None:
                logger.error("设备重连失败，返回 None")
                return None
            # 更新自身引用
            self.device = new_d
            # 重建 app_mgr，确保其持有新设备实例
            from .core.app_mgr import TikTokManager
            self.app_mgr = TikTokManager(self.device)
            logger.info("调度中心设备重连完成，device/app_mgr 已更新")
            return new_d
        except Exception as exc:
            logger.error(f"调度中心设备重连异常: {exc}")
            return None

    def run_action(self, action_class, *args, **kwargs):
        """
        动作执行引擎
        接收一个继承自 BaseAction 的类，实例化并执行。
        实现了业务的解耦和高扩展性。

        7×24 保底：自动注入 reconnect_callback，
        使 BaseAction 在硬超时后能触发设备重连。
        """
        logger.info(f"调度器开始装载动作: {action_class.__name__}")

        # 依赖注入：将设备实例、APP管理器和配置传入动作类中
        action_instance = action_class(
            u2_device=self.device,
            app_manager=self.app_mgr,
            config=self.config,
            **kwargs
        )

        # 注入重连回调（仅 BaseAction 子类需要，向后兼容非 BaseAction 调用）
        if hasattr(action_instance, "_reconnect_callback"):
            action_instance._reconnect_callback = self.reconnect_device

        # 调用 BaseAction 封装的标准 perform 方法
        return action_instance.perform(*args)

    def launch_app(self):
        """主控层封装的 APP 拉起逻辑

        7×24 无人值守兜底：抖音冷启动常遇到开屏广告 / 版本更新弹窗 / 加载慢，
        单次启动成功率约 70%。此处最多重试 3 次，每次重试前先杀进程重启抖音，
        避免单次启动失败直接 raise 导致整个任务流死亡。
        """
        import time
        max_attempts = 3
        for attempt in range(1, max_attempts + 1):
            logger.info(f"调度中心正在拉起抖音 APP（第 {attempt}/{max_attempts} 次尝试）...")
            try:
                if attempt > 1:
                    # 重试前先杀掉抖音进程，避免上一次卡在广告/弹窗的状态残留
                    logger.warning(f"启动重试 {attempt}/{max_attempts}，先杀进程再重启")
                    try:
                        self.app_mgr.stop()
                    except Exception as stop_err:
                        logger.warning(f"stop 抖音异常（忽略）：{stop_err}")
                    time.sleep(2)

                self.app_mgr.start()
                # 等待其完全启动（首次给 10s，重试给 15s 更宽裕）
                if not self.app_mgr.wait_for_foreground(timeout=15):
                    current_app = self.device.app_current()
                    logger.warning(f"抖音未进入前台，当前前台应用: {current_app}")
                    continue

                # 确保回到首页并处理可能弹出的青少年模式等弹窗
                if self.run_action(EnsureHomeAction):
                    logger.info("抖音启动完成，准备就绪。")
                    return
                logger.warning(f"EnsureHomeAction 第 {attempt}/{max_attempts} 次失败")
            except Exception as e:
                logger.warning(f"launch_app 第 {attempt}/{max_attempts} 次异常：{e}")

        raise RuntimeError(f"抖音 {max_attempts} 次启动均失败，放弃")

    def shutdown(self):
        """任务结束后的清理逻辑"""
        logger.info("任务执行完毕，清理资源...")
        # 可以选择停止 APP 或是保留当前界面，取决于业务需求
        # self.app_mgr.stop()
        logger.info("资源清理完毕，安全退出。")

