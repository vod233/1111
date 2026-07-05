from abc import ABC, abstractmethod
import logging
import os
import time
import threading
import datetime

logger = logging.getLogger(__name__)


class ActionTimeoutError(Exception):
    """Action 执行超过硬超时阈值时抛出。

    通常意味着 uiautomator2 socket 通道阻塞，需要触发设备重连。
    """
    pass


class _ActionResultBox:
    """跨线程传递 Action 执行结果/异常的容器。"""
    __slots__ = ("ret", "exc", "done")

    def __init__(self):
        self.ret = None
        self.exc = None
        self.done = False


class BaseAction(ABC):
    """
    动作基类：所有的具体业务逻辑（如刷视频、点赞、搜索、关注）都应该继承此类。
    实现了业务与设备的解耦，保证扩展性。
    集成防风控引擎，提供人性化操作接口。

    7×24 保底机制：
    - perform() 内置硬超时（默认 60s），超时触发设备重连
    - 重连后 self.d 更新为新实例，旧 socket 阻塞线程会被丢弃为 daemon
    - 超时截图存证到 logs/stuck_*.png，便于复盘
    """
    def __init__(self, u2_device, app_manager=None, config=None, **kwargs):
        """
        初始化动作类
        :param u2_device: 已经连接好的 UIAutomator2 设备实例 (d)
        :param app_manager: (可选) 应用生命周期管理器，用于辅助判断 APP 状态
        :param config: (可选) 配置字典
        """
        self.d = u2_device
        self.app = app_manager
        self.config = config or {}

        # 将剩余的 kwargs 保存为动作的动态属性，便于如 commenter_keywords 等参数传递
        for k, v in kwargs.items():
            setattr(self, k, v)

        # 默认设置全局操作超时时间 (可被子类重写)
        self.d.implicitly_wait(10.0)

        # 初始化防风控引擎
        from ..anti_detection import AntiDetectionEngine
        self.anti = AntiDetectionEngine(config=self.config)

        # 重连回调：由 ScoutTaskRunner.run_action 注入
        # 签名：reconnect_callback() -> new_u2_device_or_None
        self._reconnect_callback = None

    def human_swipe(self, sx, sy, ex, ey, duration=None):
        """人性化滑动（贝塞尔曲线 + 随机抖动）"""
        self.anti.human_swipe(self.d, sx, sy, ex, ey, duration)

    def human_swipe_curve(self, sx, sy, ex, ey, duration=None):
        """贝塞尔曲线滑动"""
        self.anti.human_swipe_curve(self.d, sx, sy, ex, ey, duration)

    def human_click(self, x, y, jitter_range=8):
        """人性化点击（坐标随机抖动）"""
        self.anti.human_click(self.d, x, y, jitter_range)

    def human_double_click(self, x, y, jitter_range=10):
        """人性化双击"""
        self.anti.human_double_click(self.d, x, y, jitter_range)

    def human_sleep(self, sleep_type='normal', custom_range=None):
        """人性化等待"""
        return self.anti.sleep(sleep_type, custom_range)

    def should_interact(self, action_type):
        """概率决策是否执行互动"""
        return self.anti.should_interact(action_type)

    def can_do(self, action_type):
        """检查每日限额"""
        return self.anti.can_do(action_type)

    @abstractmethod
    def execute(self, *args, **kwargs):
        """
        [抽象方法] 执行具体动作的入口
        子类必须实现此方法，完成真正的业务逻辑流程
        """
        pass

    def check_preconditions(self):
        """
        [钩子方法] 执行前的环境预检
        例如：判断应用是否在前台、判断是否在正确的页面等
        如果预检失败可以抛出异常或返回 False
        """
        if self.app and not self.app.is_foreground():
            logger.warning(f"应用 {self.app.package_name} 不在前台，尝试拉起...")
            self.app.start()
            self.app.wait_for_foreground()
        return True

    def _get_action_timeout(self):
        """读取硬超时配置，默认 60s。"""
        try:
            return float(self.config.get('system', {}).get('action_timeout', 60))
        except Exception:
            return 60.0

    def _screenshot_stuck(self, tag="stuck"):
        """卡死时截图存证 + dump UI，便于事后复盘。"""
        try:
            logs_dir = os.path.join(
                os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                "logs"
            )
            os.makedirs(logs_dir, exist_ok=True)
            ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
            name = f"{tag}_{self.__class__.__name__}_{ts}"
            png_path = os.path.join(logs_dir, f"{name}.png")
            xml_path = os.path.join(logs_dir, f"{name}.xml")
            try:
                self.d.screenshot(png_path)
                logger.info(f"卡死截图已保存: {png_path}")
            except Exception as e:
                logger.debug(f"截图失败: {e}")
            try:
                xml = self.d.dump_hierarchy(compressed=True)
                with open(xml_path, "w", encoding="utf-8") as f:
                    f.write(xml or "")
                logger.info(f"卡死 UI dump 已保存: {xml_path}")
            except Exception as e:
                logger.debug(f"dump UI 失败: {e}")
        except Exception as e:
            logger.debug(f"截图存证整体失败: {e}")

    def _trigger_reconnect(self):
        """触发设备重连，更新 self.d / self.app.d 引用。

        重连由外层注入的 _reconnect_callback 完成；
        若未注入回调（如单元测试直接实例化），降级为仅截图记录。
        """
        logger.error(f"动作 [{self.__class__.__name__}] 触发设备重连")
        if self._reconnect_callback is None:
            logger.warning("未注入 reconnect_callback，跳过实际重连（仅记录）")
            return False
        try:
            new_d = self._reconnect_callback()
            if new_d is not None:
                # 更新本 action 持有的设备引用
                self.d = new_d
                # 同步更新 app_manager 的设备引用，避免后续操作仍用旧 socket
                if self.app is not None:
                    try:
                        self.app.d = new_d
                    except Exception:
                        pass
                logger.info(f"动作 [{self.__class__.__name__}] 设备重连成功，已切换到新实例")
                return True
            else:
                logger.error(f"动作 [{self.__class__.__name__}] 设备重连失败")
                return False
        except Exception as e:
            logger.error(f"动作 [{self.__class__.__name__}] 重连回调异常: {e}")
            return False

    def _run_inner(self, args, kwargs, box):
        """在子线程内执行 _perform_inner，捕获所有异常。"""
        try:
            box.ret = self._perform_inner(*args, **kwargs)
        except InterruptedError as e:
            # 用户中断必须向上传递，不能被吞
            box.exc = e
        except BaseException as e:
            box.exc = e
        finally:
            box.done = True

    def _perform_inner(self, *args, **kwargs):
        """原 perform 的核心逻辑（前置检查 + execute）。"""
        # 1. 前置检查
        if not self.check_preconditions():
            logger.error(f"动作 [{self.__class__.__name__}] 前置检查失败，终止执行。")
            return False

        # 2. 执行具体逻辑
        result = self.execute(*args, **kwargs)

        logger.info(f"<== 动作执行完成: [{self.__class__.__name__}]")
        return result

    def perform(self, *args, **kwargs):
        """
        [主入口] 提供给外部调用的标准接口，包含：
        1. 前置检查
        2. 硬超时（线程哨兵，防止 uiautomator2 socket 阻塞导致整个任务流卡死）
        3. 超时触发设备重连 + 截图存证
        4. 异常捕获

        超时处理说明：
        Python 无法强制 kill 线程，超时后旧线程作为 daemon 继续阻塞，
        但其结果/异常会被丢弃；新设备实例已重连，后续 action 在新 socket 上跑。
        旧线程通常会在 socket 重连后被 uiautomator2 抛错自然退出。
        """
        logger.info(f"==> 准备执行动作: [{self.__class__.__name__}]")

        timeout = self._get_action_timeout()
        box = _ActionResultBox()

        # 用 daemon 子线程执行实际动作，主线程做超时哨兵
        worker = threading.Thread(
            target=self._run_inner,
            args=(args, kwargs, box),
            name=f"Action-{self.__class__.__name__}",
            daemon=True,
        )
        worker.start()
        worker.join(timeout)

        if worker.is_alive():
            # 仍在跑 → uiautomator2 socket 阻塞
            logger.error(
                f"⚠️ 动作 [{self.__class__.__name__}] 超时 {timeout}s 未返回，判定为 socket 阻塞"
            )
            # 1. 截图存证（用旧 d，可能成功也可能失败）
            self._screenshot_stuck(tag="stuck")
            # 2. 触发设备重连（杀 atx-agent + 重建 u2 socket）
            reconnected = self._trigger_reconnect()
            # 3. 抛超时异常，由上层决定是否重试当前 action 或跳过
            raise ActionTimeoutError(
                f"{self.__class__.__name__} 超时 {timeout}s（重连{'成功' if reconnected else '失败'}）"
            )

        # 线程已结束，回放异常或结果
        if box.exc is not None:
            if isinstance(box.exc, InterruptedError):
                raise box.exc
            logger.error(
                f"执行动作 [{self.__class__.__name__}] 时发生未捕获异常: {box.exc}",
                exc_info=box.exc,
            )
            return False
        return box.ret
