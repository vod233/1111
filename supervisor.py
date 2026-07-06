#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
supervisor.py — 7×24 进程级守护
================================
职责：
1. 拉起业务子进程（worker 模式），子进程崩溃自动重启
2. 限制单次最长运行时长（默认 6h），到期主动重启释放内存（防内存泄漏累积）
3. 5 分钟内崩溃 N 次进入冷却 M 分钟（避免疯狂重启循环）
4. supervisor 自身日志独立写入 logs/supervisor.log，便于事后排查
5. 优雅退出：收到 Ctrl+C / SIGTERM 转发给子进程并等待其退出

部署方式（Windows 计划任务）：
    # 创建开机自启任务
    schtasks /Create /TN "DouyinSupervisor" /TR "python D:\\BUG\\shangxian--24-\\supervisor.py" /SC ONLOGON /RL HIGHEST

    # 或每 5 分钟检查 supervisor 是否存活（双保险，supervisor 已在跑则跳过）
    schtasks /Create /TN "DouyinSupervisorWatchdog" /TR "python D:\\BUG\\shangxian--24-\\supervisor.py --ensure-running" /SC MINUTE /MO 5

    # 命令行手动运行
    python supervisor.py

    # worker 模式（由 supervisor 自动调用，无需手动执行）
    python supervisor.py --worker [--serial xxx] [--config path/to/yaml]

配置项（dy/config/test_settings.yaml 增加 system 段，可选）：
    system:
      max_runtime_hours: 6           # 单次最长运行，到期主动重启
      crash_threshold: 3             # 5 分钟内崩溃熔断阈值
      cooldown_minutes: 30           # 熔断冷却
      restart_delay_seconds: 10      # 崩溃后重启间隔
      action_timeout: 60             # 单 Action 硬超时（被 base_action 读取）
"""
import os
import sys
import time
import signal
import logging
import subprocess
import datetime
import traceback

# 确保项目根目录在 sys.path（worker 模式 import dy.* 需要）
PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)
os.chdir(PROJECT_ROOT)

LOGS_DIR = os.path.join(PROJECT_ROOT, "logs")
os.makedirs(LOGS_DIR, exist_ok=True)
SUPERVISOR_LOG = os.path.join(LOGS_DIR, "supervisor.log")

# supervisor 独立日志（不污染业务日志文件）
_supervisor_logger = logging.getLogger("supervisor")
_supervisor_logger.setLevel(logging.INFO)
_fh = logging.FileHandler(SUPERVISOR_LOG, encoding="utf-8")
_fh.setFormatter(logging.Formatter("%(asctime)s - %(levelname)s - %(message)s"))
_sh = logging.StreamHandler()
_sh.setFormatter(logging.Formatter("%(asctime)s - %(levelname)s - %(message)s"))
_supervisor_logger.addHandler(_fh)
_supervisor_logger.addHandler(_sh)
logger = _supervisor_logger

# 默认配置（可被 dy/config/test_settings.yaml 的 system 段覆盖）
DEFAULTS = {
    "max_runtime_hours": 6,
    "crash_threshold": 3,        # 5 分钟内崩溃次数
    "crash_window_minutes": 5,
    "cooldown_minutes": 30,
    "restart_delay_seconds": 10,
}


def _load_system_config():
    """从 dy/config/test_settings.yaml 读取 system 段，覆盖默认值。"""
    cfg = dict(DEFAULTS)
    try:
        import yaml
        config_path = os.path.join(PROJECT_ROOT, "dy", "config", "test_settings.yaml")
        if os.path.exists(config_path):
            with open(config_path, "r", encoding="utf-8") as f:
                loaded = yaml.safe_load(f) or {}
            sys_cfg = loaded.get("system") or {}
            for k in DEFAULTS:
                if k in sys_cfg:
                    try:
                        cfg[k] = type(DEFAULTS[k])(sys_cfg[k])
                    except Exception:
                        pass
    except Exception as e:
        logger.warning(f"读取 system 配置失败，使用默认值: {e}")
    return cfg


# ====================================================================
# Worker 模式：实际跑业务的子进程入口
# ====================================================================

def run_worker(serial=None, config_path=None):
    """子进程模式：拉起 TikTokTaskFlow 跑业务。

    会自动选择全部已连接设备并发执行（除非 --serial 指定单台）。
    任何未捕获异常都会让本进程退出，由 supervisor 重启。

    重要约束：
    - 本入口与 GUI 后端 (backend/main.py) 互斥，不可同时运行，
      否则同一台设备会被两个进程同时操作。
    - supervisor 模式下 GUI 的"任务状态"面板不可用（无 status_reporter 注入）。
    """
    import concurrent.futures
    import yaml
    from dy.logger_config import setup_logger
    from dy.task_runner import TikTokTaskFlow
    from dy.multi_device import get_connected_devices

    # 初始化业务日志（创建 logs/YYYY-MM-DD_HH-MM-SS.log）
    setup_logger()
    logger.info("=" * 60)
    logger.info("🚀 supervisor worker 启动")
    logger.info(f"PROJECT_ROOT={PROJECT_ROOT}")
    logger.info(f"config_path={config_path}")
    logger.info("=" * 60)

    # —— License 校验（与 backend/main.py / start_task.py 保持一致）——
    # 避免无授权运行；校验失败直接退出，由 supervisor 延迟重启
    try:
        from social_license import DEFAULT_LICENSE_SERVER_URL, LicenseError, verify_license
        api_cfg_path = os.path.join(PROJECT_ROOT, "dy", "config", "api_settings.yaml")
        license_key = ""
        license_server = DEFAULT_LICENSE_SERVER_URL
        if os.path.exists(api_cfg_path):
            with open(api_cfg_path, "r", encoding="utf-8") as f:
                api_cfg = yaml.safe_load(f) or {}
            zhineng = api_cfg.get("zhineng_reply", {}) or {}
            lic = zhineng.get("license", {}) or {}
            license_key = (lic.get("key") or zhineng.get("license_key") or "").strip()
            license_server = (lic.get("server_url") or zhineng.get("cloud_base_url") or DEFAULT_LICENSE_SERVER_URL).strip()
        if not license_key:
            logger.error("❌ 未配置授权码，worker 退出（请在 GUI 中先配置授权码）")
            time.sleep(30)  # 避免疯狂重启
            sys.exit(1)
        auth_info = verify_license(license_key, license_server)
        logger.info(f"✅ 授权校验通过：{auth_info.get('customer_name', '')}，剩余积分 {auth_info.get('balance_credits', 0)}")
        if int(auth_info.get("balance_credits", 0) or 0) <= 0:
            logger.error("❌ 授权码积分不足，worker 退出")
            time.sleep(30)
            sys.exit(1)
    except LicenseError as e:
        logger.error(f"❌ 授权校验失败：{e}，worker 退出")
        time.sleep(30)
        sys.exit(1)
    except Exception as e:
        logger.warning(f"授权校验异常（继续运行）：{e}")

    if config_path is None:
        config_path = os.path.join(PROJECT_ROOT, "dy", "config", "test_settings.yaml")

    # 确定要跑的设备列表
    if serial:
        serials = [serial]
    else:
        serials = get_connected_devices()
        if not serials:
            logger.error("❌ 未检测到任何连接的设备，worker 退出（supervisor 会延迟重启）")
            time.sleep(15)  # 避免无设备时疯狂重启
            sys.exit(1)
    logger.info(f"🎯 目标设备: {serials}")

    def _run_one(s):
        """单台设备的任务执行器。"""
        # 每台设备独立实例化，异常不传播到外层
        dev_logger = logging.getLogger(f"device.{s}")
        dev_logger.info(f"==> 开始执行设备任务: {s}")
        try:
            task_flow = TikTokTaskFlow(serial=s, config_path=config_path)
            task_flow.start()
        except KeyboardInterrupt:
            dev_logger.info(f"设备 {s} 收到中断信号，退出")
            raise
        except Exception as e:
            dev_logger.error(f"设备 {s} 任务异常退出: {e}")
            dev_logger.error(traceback.format_exc())
            # 不 re-raise，让其他设备继续跑；本设备线程结束
        finally:
            dev_logger.info(f"<== 设备 {s} 任务线程结束")

    # 多设备并发；单设备直接跑
    if len(serials) == 1:
        _run_one(serials[0])
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=len(serials)) as ex:
            futures = {ex.submit(_run_one, s): s for s in serials}
            for fut in concurrent.futures.as_completed(futures):
                s = futures[fut]
                try:
                    fut.result()
                except KeyboardInterrupt:
                    raise
                except Exception as e:
                    logger.error(f"设备 {s} future 异常: {e}")

    logger.info("✅ 所有设备任务已结束，worker 进程退出")


# ====================================================================
# Supervisor 模式：守护进程
# ====================================================================

class ProcessSupervisor:
    """进程级守护：拉起 worker 子进程，崩溃重启，到期轮换，熔断冷却。"""

    def __init__(self):
        self.cfg = _load_system_config()
        self.crash_timestamps = []   # 最近崩溃时间戳列表
        self.current_proc = None     # 当前 worker 子进程
        self._stop = False           # supervisor 自身退出标识

    def _worker_cmd(self):
        """构造 worker 子进程命令。"""
        return [sys.executable, os.path.abspath(__file__), "--worker"]

    def _spawn_worker(self):
        """拉起一个 worker 子进程。"""
        cmd = self._worker_cmd()
        logger.info(f"拉起 worker 子进程: {' '.join(cmd)}")
        # CREATE_NEW_PROCESS_GROUP：让 Ctrl+C 不会直接传播到子进程，
        # 由 supervisor 显式转发信号，便于子进程做清理
        creationflags = 0
        if os.name == "nt":
            creationflags = subprocess.CREATE_NEW_PROCESS_GROUP
        self.current_proc = subprocess.Popen(
            cmd,
            cwd=PROJECT_ROOT,
            # 子进程输出直接继承到当前控制台/日志
            stdout=sys.stdout,
            stderr=sys.stderr,
            creationflags=creationflags,
        )
        return self.current_proc

    def _terminate_worker(self, graceful=True):
        """终止当前 worker 子进程。"""
        if not self.current_proc:
            return
        proc = self.current_proc
        if proc.poll() is not None:
            return  # 已退出
        logger.warning(f"终止 worker (pid={proc.pid}, graceful={graceful})")
        try:
            if graceful:
                # Windows: 发送 CTRL_BREAK_EVENT 到进程组（模拟 Ctrl+C）
                if os.name == "nt":
                    proc.send_signal(signal.CTRL_BREAK_EVENT)
                else:
                    proc.terminate()
                # 等待 10s 优雅退出
                try:
                    proc.wait(timeout=10)
                    return
                except subprocess.TimeoutExpired:
                    logger.warning("worker 10s 内未退出，强制 kill")
            # 强制 kill
            proc.kill()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                logger.error("worker 强制 kill 后仍不退出，放弃等待")
        except Exception as e:
            logger.error(f"终止 worker 异常: {e}")

    def _enter_cooldown(self):
        """进入熔断冷却。"""
        cooldown = self.cfg["cooldown_minutes"]
        logger.error(f"🔥 触发熔断，进入 {cooldown} 分钟冷却（避免疯狂重启）")
        end = time.time() + cooldown * 60
        while time.time() < end:
            if self._stop:
                return
            remaining = int((end - time.time()) / 60) + 1
            logger.info(f"冷却中，剩余约 {remaining} 分钟...")
            time.sleep(60)

    def _signal_handler(self, signum, frame):
        """supervisor 收到信号：先优雅终止 worker，再退出。"""
        sig_name = signal.Signals(signum).name if hasattr(signal, "Signals") else str(signum)
        logger.info(f"supervisor 收到信号 {sig_name}，准备退出")
        self._stop = True
        self._terminate_worker(graceful=True)

    def run_forever(self):
        """主循环：拉起 → 监控 → 重启。"""
        # 注册信号
        try:
            signal.signal(signal.SIGINT, self._signal_handler)
            signal.signal(signal.SIGTERM, self._signal_handler)
        except Exception:
            pass  # Windows 对部分信号支持有限

        max_runtime = self.cfg["max_runtime_hours"] * 3600
        crash_window = self.cfg["crash_window_minutes"] * 60
        crash_threshold = self.cfg["crash_threshold"]
        restart_delay = self.cfg["restart_delay_seconds"]

        logger.info("=" * 60)
        logger.info("🛡️  supervisor 启动（守护模式）")
        logger.info(f"配置: {self.cfg}")
        logger.info(f"日志文件: {SUPERVISOR_LOG}")
        logger.info("=" * 60)

        while not self._stop:
            start_time = time.time()
            proc = self._spawn_worker()

            # 监控循环：等待子进程退出，或到达最长运行时长
            while not self._stop:
                ret = proc.poll()
                if ret is not None:
                    # 子进程已退出
                    elapsed = time.time() - start_time
                    if elapsed >= max_runtime:
                        logger.info(
                            f"worker 到达最长运行 {self.cfg['max_runtime_hours']}h 主动退出"
                            f"（实际 {elapsed/3600:.2f}h），supervisor 准备重启"
                        )
                        # 正常轮换，不计入崩溃
                        break
                    else:
                        logger.warning(f"worker 异常退出 (code={ret}, 运行 {elapsed:.0f}s)")
                        # 记录崩溃时间戳
                        now = time.time()
                        self.crash_timestamps = [
                            t for t in self.crash_timestamps if now - t < crash_window
                        ]
                        self.crash_timestamps.append(now)
                        if len(self.crash_timestamps) >= crash_threshold:
                            logger.error(
                                f"⚠️ {self.cfg['crash_window_minutes']} 分钟内崩溃 "
                                f"{len(self.crash_timestamps)} 次，触发熔断"
                            )
                            self.crash_timestamps = []
                            self._enter_cooldown()
                        break

                # 检查是否到达最长运行时长
                if time.time() - start_time >= max_runtime:
                    logger.info(
                        f"worker 已运行 {self.cfg['max_runtime_hours']}h，"
                        f"主动终止并重启（释放内存）"
                    )
                    self._terminate_worker(graceful=True)
                    break

                time.sleep(5)  # 5s 轮询一次

            if self._stop:
                break

            # 重启前延迟
            logger.info(f"{restart_delay}s 后重启 worker...")
            time.sleep(restart_delay)

        logger.info("supervisor 已退出")


# ====================================================================
# --ensure-running 模式：用于计划任务"看门狗的看门狗"
# ====================================================================

def ensure_running():
    """检查 supervisor 是否已在运行，未运行则拉起一个。

    用于 schtasks 周期性触发，作为 supervisor 自身崩溃的兜底。
    通过文件锁（logs/supervisor.pid）判断是否已有实例在跑。
    """
    pid_file = os.path.join(LOGS_DIR, "supervisor.pid")
    # 检查 pid 文件中的进程是否存活
    if os.path.exists(pid_file):
        try:
            with open(pid_file, "r") as f:
                old_pid = int(f.read().strip())
            # Windows 检查进程存活
            try:
                import ctypes
                kernel32 = ctypes.windll.kernel32
                PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
                handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, old_pid)
                if handle:
                    kernel32.CloseHandle(handle)
                    logger.info(f"supervisor 已在运行 (pid={old_pid})，跳过")
                    return
            except Exception:
                pass
        except Exception:
            pass

    # 未在运行，拉起一个新的 supervisor（detached）
    logger.info("supervisor 未运行，拉起新实例")
    cmd = [sys.executable, os.path.abspath(__file__)]
    if os.name == "nt":
        # DETACHED_PROCESS：完全脱离当前控制台
        subprocess.Popen(
            cmd, cwd=PROJECT_ROOT,
            creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    else:
        subprocess.Popen(
            cmd, cwd=PROJECT_ROOT,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    logger.info("新 supervisor 已拉起")


# ====================================================================
# 入口
# ====================================================================

def _parse_args(argv):
    """简单参数解析。"""
    args = {
        "worker": False,
        "ensure_running": False,
        "serial": None,
        "config": None,
    }
    i = 1
    while i < len(argv):
        a = argv[i]
        if a == "--worker":
            args["worker"] = True
        elif a == "--ensure-running":
            args["ensure_running"] = True
        elif a == "--serial":
            i += 1
            args["serial"] = argv[i] if i < len(argv) else None
        elif a == "--config":
            i += 1
            args["config"] = argv[i] if i < len(argv) else None
        i += 1
    return args


def main():
    args = _parse_args(sys.argv)

    if args["ensure_running"]:
        ensure_running()
        return

    if args["worker"]:
        # worker 模式：跑业务，崩溃即退出（由 supervisor 重启）
        try:
            run_worker(serial=args["serial"], config_path=args["config"])
        except KeyboardInterrupt:
            logger.info("worker 收到 Ctrl+C，退出")
        except Exception as e:
            logger.error(f"worker 顶层异常: {e}")
            logger.error(traceback.format_exc())
            sys.exit(1)
        return

    # 默认：supervisor 守护模式
    # 写入 pid 文件（供 --ensure-running 判断）
    pid_file = os.path.join(LOGS_DIR, "supervisor.pid")
    try:
        with open(pid_file, "w") as f:
            f.write(str(os.getpid()))
    except Exception:
        pass

    sup = ProcessSupervisor()
    try:
        sup.run_forever()
    finally:
        try:
            if os.path.exists(pid_file):
                os.remove(pid_file)
        except Exception:
            pass


if __name__ == "__main__":
    main()
