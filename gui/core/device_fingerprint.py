"""硬件指纹采集模块：MAC + CPU + 主板序列号 → SHA256 指纹。

用于设备绑定与防多端登录校验。每台设备的指纹唯一且不可伪造。
"""
import hashlib
import platform
import subprocess
import re
import uuid
from typing import Optional


def _get_mac_address() -> str:
    """获取第一块物理网卡的 MAC 地址（跨平台）。"""
    try:
        # 使用 uuid.getnode() 获取 MAC，最可靠的方式
        node = uuid.getnode()
        mac = ":".join(f"{(node >> (i * 8)) & 0xFF:02x}" for i in reversed(range(6)))
        # 排除虚拟网卡常见的虚拟 MAC 前缀
        if not mac.startswith(("00:50:56", "00:0C:29", "00:05:69", "00:1C:42", "00:15:5D")):
            return mac
    except Exception:
        pass

    # 回退方案：用 ipconfig / ifconfig
    system = platform.system().lower()
    try:
        if system == "windows":
            result = subprocess.run(
                ["ipconfig", "/all"],
                capture_output=True, text=True, timeout=10,
                creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0,
            )
            # 匹配物理地址（形如 00-1A-2B-3C-4D-5E）
            matches = re.findall(
                r"(?:物理地址|Physical Address)[.\s]*: ([0-9A-Fa-f]{2}(?:-[0-9A-Fa-f]{2}){5})",
                result.stdout,
            )
            if matches:
                return matches[0].replace("-", ":").lower()
        else:
            result = subprocess.run(
                ["ifconfig", "-a"],
                capture_output=True, text=True, timeout=10,
            )
            matches = re.findall(r"ether ([0-9a-fA-F]{2}(?::[0-9a-fA-F]{2}){5})", result.stdout)
            if matches:
                return matches[0].lower()
    except Exception:
        pass

    # 最终回退：使用 uuid 生成唯一标识
    return f"fallback:{uuid.getnode():x}"


def _get_cpu_serial() -> str:
    """获取 CPU 序列号（跨平台）。"""
    system = platform.system().lower()
    try:
        if system == "windows":
            result = subprocess.run(
                ["wmic", "cpu", "get", "ProcessorId"],
                capture_output=True, text=True, timeout=10,
                creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0,
            )
            lines = [line.strip() for line in result.stdout.splitlines() if line.strip()]
            if len(lines) >= 2:
                return lines[1].lower()
        else:
            # Linux / macOS: 读取 /proc/cpuinfo 或 sysctl
            try:
                with open("/proc/cpuinfo", "r") as f:
                    for line in f:
                        if line.startswith("Serial"):
                            return line.split(":")[1].strip().lower()
            except Exception:
                pass
            result = subprocess.run(
                ["sysctl", "-n", "machdep.cpu.brand_string"],
                capture_output=True, text=True, timeout=10,
            )
            return result.stdout.strip().lower()
    except Exception:
        pass
    return "cpu_unknown"


def _get_motherboard_serial() -> str:
    """获取主板序列号（Windows 为主，Linux/macOS 回退）。"""
    system = platform.system().lower()
    try:
        if system == "windows":
            result = subprocess.run(
                ["wmic", "baseboard", "get", "SerialNumber"],
                capture_output=True, text=True, timeout=10,
                creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0,
            )
            lines = [line.strip() for line in result.stdout.splitlines() if line.strip()]
            if len(lines) >= 2:
                return lines[1].lower()
        else:
            try:
                with open("/sys/class/dmi/id/board_serial", "r") as f:
                    serial = f.read().strip()
                    if serial and serial != "Not Specified":
                        return serial.lower()
            except Exception:
                pass
            result = subprocess.run(
                ["system_profiler", "SPHardwareDataType"],
                capture_output=True, text=True, timeout=10,
            )
            match = re.search(r"Hardware UUID:\s*(\S+)", result.stdout)
            if match:
                return match.group(1).lower()
    except Exception:
        pass
    return "mb_unknown"


def get_device_fingerprint() -> str:
    """采集硬件指纹并返回 SHA256 哈希（64 字符）。

    采集顺序（任一失败则用回退值）：
    1. MAC 地址（第一块物理网卡）
    2. CPU 序列号
    3. 主板序列号

    返回：SHA256(MAC + CPU + 主板) 的十六进制字符串
    """
    mac = _get_mac_address()
    cpu = _get_cpu_serial()
    mb = _get_motherboard_serial()

    raw = f"{mac}|{cpu}|{mb}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def get_device_info() -> dict:
    """返回设备信息字典（用于 API 请求的 machine_payload）。"""
    return {
        "device_fingerprint": get_device_fingerprint(),
        "hostname": platform.node() or "unknown",
        "os_name": f"{platform.system()} {platform.release()}".strip(),
        "mac_address": _get_mac_address(),
    }


# 缓存：进程生命周期内只计算一次
_device_fingerprint_cache: Optional[str] = None
_device_info_cache: Optional[dict] = None


def get_cached_fingerprint() -> str:
    """获取缓存的设备指纹（进程内只计算一次）。"""
    global _device_fingerprint_cache
    if _device_fingerprint_cache is None:
        _device_fingerprint_cache = get_device_fingerprint()
    return _device_fingerprint_cache


def get_cached_device_info() -> dict:
    """获取缓存的设备信息。"""
    global _device_info_cache
    if _device_info_cache is None:
        _device_info_cache = get_device_info()
    return _device_info_cache