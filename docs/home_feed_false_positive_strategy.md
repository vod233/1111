# 误判为首页流的兜底策略

> 本文档整理当前项目中所有关于"误判为首页推荐流"的检测与兜底机制，涵盖判定规则、调用时机、多层恢复链路与配置阈值。

---

## 一、首页流判定规则（核心）

### 1.1 判定函数

**位置**：[`dy/task_runner.py:231-261`](../dy/task_runner.py#L231-L261) `_is_home_feed_page()`

### 1.2 判定规则（单一特征，最严格）

| 特征维度 | 判定条件 | 说明 |
|---|---|---|
| **正向特征** | 出现首页 Tab 关键词 ≥2 个 | 关键词列表：`推荐 / 我` |

**最终判定**：`is_home = (matched_tabs >= 2)`

即：UI 中同时出现"推荐"和"我"两个关键词，即直接判定为首页推荐流，无需任何反向特征排除。

### 1.3 设计理由

- **为什么选"推荐"+"我"**：
  - "推荐"是抖音首页顶部 Tab 栏的稳定特征
  - "我"是抖音底部导航栏的稳定特征（个人中心入口）
  - 两者分属顶部 Tab 和底部导航，**同时出现才能构成首页特征**
  - 搜索结果视频页绝不会同时出现这两个关键词
- **为什么不需要反向特征排除**：
  - "推荐"+"我"的组合在搜索视频页中无法同时存在
  - 即使作者名/文案偶然含"推荐"，底部导航"我"在搜索视频页不显示
  - 单一正向特征已足够可靠，反向特征反而可能因 UI 变更失效
- **首页推荐流 vs 搜索视频页的本质区别**：
  - 首页推荐流：顶部 Tab 栏有"推荐" + 底部导航有"我"
  - 搜索结果视频页：顶部是返回箭头/搜索框，**无"推荐" Tab**，底部导航也可能被隐藏

### 1.4 核心代码

```python
home_tabs = ("推荐", "我")
matched_tabs = [tab for tab in home_tabs if tab in ui_xml]
is_home = len(matched_tabs) >= 2
```

### 1.5 调试日志

- **判定为首页**（WARNING）：`检测到首页推荐流: matched_tabs=['推荐','我'] (出现首页 Tab 关键词 推荐+我 即判定为首页)`
- **未判定为首页**：不输出日志（避免日志噪音）

---

## 二、检测调用点（覆盖时机）

### 2.1 全局检测点

| # | 调用位置 | 文件位置 | 作用 |
|---|---|---|---|
| 1 | `_recover_to_video_page` 双重校验 | [task_runner.py:355](../dy/task_runner.py#L355) | 视频页确认时同步校验是否首页流 |
| 2 | 提取视频信息前 | [task_runner.py:1122](../dy/task_runner.py#L1122) | 每个视频开始时检测 |
| 3 | 提取视频信息后 | [task_runner.py:1146](../dy/task_runner.py#L1146) | 提取完成后检测 |
| 4 | 滑动下一个视频前 | [task_runner.py:1260](../dy/task_runner.py#L1260) | 下滑前检测 |
| 5 | **下滑后立即检测（加固1）** | [task_runner.py:1294](../dy/task_runner.py#L1294) | 填补下滑到下一轮检测的间隙 |
| 6 | `_run_feature_safely` 动作前后 | [task_runner.py:359+](../dy/task_runner.py#L359) | 每个功能动作建立硬边界 |
| 7 | 模式四 handler 入口 | [mode4/handler.py](../mode4/handler.py) | 复用全局 `_is_home_feed_page` |

### 2.2 加固1：下滑后立即检测

**问题背景**：原代码在 `SwipeNextVideoAction` 执行后到下一轮循环检测之间存在间隙，抖音偶发会在下滑时插入推荐流，若不立即捕获会停留在首页刷视频。

**修复**：在下滑后立即调用 `_is_home_feed_page()`，检测到则触发多层兜底恢复。

---

## 三、多层兜底恢复链路

### 3.1 整体架构

```
检测到首页流逃逸
        │
        ▼
┌─────────────────────────────────────┐
│ Level 2: _reset_and_reenter_video_flow │  ← 常规重置回搜索流
│  ResetToSearchAction → EnterSearchAction │
│  → ApplyFiltersAction → EnterFirstVideo │
└─────────────────────────────────────┘
        │ 失败
        ▼
   累加 home_feed_escapes
        │
        │ ≥ MAX_HOME_FEED_ESCAPES (3次)
        ▼
┌─────────────────────────────────────┐
│ Level 2.5: _hard_reset_app           │  ← APP 级硬重启
│  截图 → 杀进程 → 重连 uiautomator2     │
│  → 重新拉起抖音 → 重新搜索+筛选+进入   │
└─────────────────────────────────────┘
        │ 失败
        ▼
   累加 hard_reset_failures
        │
        │ ≥ MAX_HARD_RESET_FAILURES (2次)
        ▼
┌─────────────────────────────────────┐
│ Level 3: sys.exit(1)                  │  ← 进程级退出
│  由 supervisor 接管，崩溃重启          │
└─────────────────────────────────────┘
```

### 3.2 Level 2：常规重置回搜索流

**函数**：[`_reset_and_reenter_video_flow`](../dy/task_runner.py#L946)

**流程**：
1. `ResetToSearchAction` — 重置回搜索页
2. `EnterSearchAction(keyword)` — 重新搜索当前关键词
3. `ApplyFiltersAction(sort_mode)` — 重新应用筛选
4. `EnterFirstVideoAction` — 进入第一个视频
5. `_recover_to_video_page(max_back=2)` — 确认回到视频页

**适用场景**：抖音偶发插入推荐流、单次逃逸

### 3.3 Level 2.5：APP 级硬重启

**函数**：[`_hard_reset_app`](../dy/task_runner.py#L971)

**触发条件**：`home_feed_escapes >= MAX_HOME_FEED_ESCAPES`（默认 3 次）

**流程**：
1. 截图存证当前状态
2. 杀抖音进程（清理冻结状态）
3. 重连 uiautomator2（旧 socket 可能已失效）
4. 重新拉起抖音（3 次重试）
5. 重新搜索当前关键词 + 应用筛选 + 进入第一个视频

**适用场景**：反复逃逸形成死循环、抖音 APP 整体冻结

**严格约束**：
- 不重建 `AntiDetectionEngine`（单例，保留 daily_limit 计数）
- 不重置 `current_keyword` / `last_share_token` / `last_description`
- 不重置 `is_stopped` / `is_paused`（用户停止指令优先）
- 每一步插入 `_check_stop()`，用户可中断

### 3.4 Level 3：进程级退出

**触发条件**：`hard_reset_failures >= MAX_HARD_RESET_FAILURES`（默认 2 次）

**动作**：`sys.exit(1)` 主动退出，由 [supervisor.py](../dy/supervisor.py) 接管，触发崩溃重启。

**适用场景**：连续硬重启失败，系统严重故障

---

## 四、配置阈值

### 4.1 阈值常量

| 常量 | 默认值 | 位置 | 作用 |
|---|---|---|---|
| `MAX_HOME_FEED_ESCAPES` | 3 | [task_runner.py:1099](../dy/task_runner.py#L1099) | 连续逃逸达阈值则升级硬重启 |
| `MAX_HARD_RESET_FAILURES` | 2 | [task_runner.py:1091](../dy/task_runner.py#L1091) | 硬重启连续失败达阈值则退出进程 |
| `recovery_failures` 阈值 | 3 | [task_runner.py:1122](../dy/task_runner.py#L1122) | Level 2 重置失败达阈值则升级硬重启 |

### 4.2 计数器重置规则

| 场景 | 重置动作 |
|---|---|
| 本轮循环未发生逃逸 | `home_feed_escapes = 0` |
| Level 2 重置成功 | `home_feed_escapes = 0`（恢复正常计数） |
| Level 2.5 硬重启成功 | `home_feed_escapes = 0` + `recovery_failures = 0` + `hard_reset_failures = 0`（全部重置） |

---

## 五、模式四专属优化

### 5.1 私信后返回视频页（2 次 back）

**位置**：[`dy/actions/interaction.py:647-672`](../dy/actions/interaction.py#L647-L672) `_return_to_video_page()`

**返回链路**：私信页 → 作者主页 → 视频页（共 2 次 back）

**关键设计**：
- 循环次数固定为 **2 次**（原为 4 次），避免多按 back 返回到首页推荐流
- 每次 back 后强制 `time.sleep(0.5)` 等待 UI 稳定，避免极速测试模式下 0.05s 等待导致漏判
- 2 次后仍未到视频页则返回 False，由上层 `_recover_to_video_page` 兜底

**问题背景**：原代码循环 4 次，极速测试模式下 `human_sleep('normal')` 仅 0.05s，UI 切换动画未完成就检测，导致前 2 次都漏判，继续按第 3、4 次 back，结果返回到首页推荐流。

---

## 六、防误判设计原则

### 6.1 核心原则

> **宁可误判重置，不可漏判停留**

- **误判代价**：触发 `_reset_and_reenter_video_flow` 重置回搜索流（代价可控，约 5-10 秒）
- **漏判代价**：脚本停在首页无限刷视频（代价不可控，需人工干预）

### 6.2 误判场景与规避

| 误判场景 | 规避措施 |
|---|---|
| 视频页偶然出现"推荐"或"我"单关键词 | 要求 ≥2 个关键词同时出现才触发 |
| 视频页作者名含"我"字样 | 需同时出现"推荐"才触发，单关键词不判定 |
| 视频页文案含"推荐"字样 | 需同时出现"我"才触发，单关键词不判定 |
| 极速测试模式等待过短 | 关键步骤强制 `time.sleep` 不依赖 `human_sleep` |

### 6.3 漏判场景与规避

| 漏判场景 | 规避措施 |
|---|---|
| 抖音版本 UI 变更导致 Tab 文案消失 | "推荐"+"我"是抖音核心稳定特征，跨版本一致 |
| 下滑后间隙期跳到首页 | 加固1：下滑后立即检测 |
| 单次检测漏判 | 多层兜底（Level 2 → 2.5 → 3）累计逃逸次数升级处理 |
| 反复逃逸形成死循环 | Level 2.5 硬重启打破死循环 |

---

## 七、相关文件索引

| 文件 | 作用 |
|---|---|
| [dy/task_runner.py](../dy/task_runner.py) | 核心检测逻辑、多层兜底链路 |
| [dy/actions/interaction.py](../dy/actions/interaction.py) | 模式四私信后返回视频页（2次back） |
| [dy/actions/navigation.py](../dy/actions/navigation.py) | ApplyFiltersAction 筛选面板加固（避免误触首页） |
| [dy/actions/locators.py](../dy/actions/locators.py) | 多定位器兜底（避免因 ID 失效导致误操作） |
| [mode4/handler.py](../mode4/handler.py) | 模式四专属处理（复用全局检测） |
| [dy/supervisor.py](../dy/supervisor.py) | Level 3 进程级重启接管 |

---

## 八、变更历史

| 日期 | 变更 | 说明 |
|---|---|---|
| 2026-07-05 | 判定规则收紧为"推荐"+"我" | 关键词列表改为 `("推荐", "我")`，≥2 个即判定，移除反向特征排除 |
| 2026-07-05 | 加固1：下滑后立即检测 | 填补下滑到下一轮检测的间隙 |
| 2026-07-05 | 加固2：全局检测规则统一 | tabs 阈值统一为 ≥2 |
| 2026-07-05 | 多层兜底链路 | 新增 home_feed_escapes 计数器 + Level 2.5 硬重启 |
| 2026-07-05 | 模式四返回视频页优化 | back 次数从 4 改为 2，避免多按返回到首页 |
