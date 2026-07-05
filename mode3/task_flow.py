"""模式3：自定义评论截流任务流"""
import random
import logging
from dy.actions.commenting import (
    OpenCommentSectionAction,
    PostCommentAction,
    ProcessCommentSectionAction,
)
from dy.actions.locators import TikTokLocators as L
from dy.anti_detection import HumanSleep

logger = logging.getLogger(__name__)


class Mode3TaskFlow:
    """模式3：自定义评论截流
    流程：打开评论区 -> 发送自定义主评论 -> 识别意向客户 -> 发送自定义楼中楼回复
    """
    
    def __init__(self, task_runner, config, db_manager, anti_detection_engine):
        """
        Args:
            task_runner: TikTokTaskFlow 实例
            config: 配置字典
            db_manager: 数据库管理器
            anti_detection_engine: 防风控引擎
        """
        self.task_runner = task_runner
        self.config = config
        self.db = db_manager
        self.anti = anti_detection_engine
        
        # 模式3专属配置
        self.mode3_comments = config.get('interaction', {}).get('mode3_comments', [])
        self.mode3_intent_keywords = config.get('interaction', {}).get('mode3_intent_keywords', [])
        self.mode3_replies = config.get('interaction', {}).get('mode3_replies', [])
    
    def execute(self, video_id, video_title, video_started_at):
        """执行模式3完整流程
        
        Args:
            video_id: 视频ID
            video_title: 视频标题
            video_started_at: 视频开始处理的时间戳
            
        Returns:
            dict: 执行结果统计
        """
        logger.info(f"[模式3] 开始执行 - 视频: {video_title}")
        
        result = {
            'main_comment_sent': False,
            'intent_found': False,
            'reply_sent': False,
            'intent_comment_text': '',
            'reply_text': '',
        }
        
        try:
            # 步骤1：打开评论区（复用模式2逻辑）
            logger.info("[模式3] 步骤1：打开评论区")
            if not self._open_comment_section():
                logger.warning("[模式3] 打开评论区失败，跳过")
                return result
            
            # 步骤2：发送自定义主评论
            logger.info("[模式3] 步骤2：发送自定义主评论")
            if self.mode3_comments:
                main_comment = random.choice(self.mode3_comments)
                if self._send_main_comment(main_comment):
                    result['main_comment_sent'] = True
                    logger.info(f"[模式3] 主评论发送成功: {main_comment}")
                    self.db.update_interaction(video_id, "comment")
                else:
                    logger.warning("[模式3] 主评论发送失败")
            else:
                logger.warning("[模式3] 未配置自定义主评论，跳过")
            
            # 步骤3：识别意向客户
            logger.info("[模式3] 步骤3：识别意向客户")
            if self.mode3_intent_keywords:
                intent_comment = self._find_intent_comment()
                if intent_comment:
                    result['intent_found'] = True
                    result['intent_comment_text'] = intent_comment['text']
                    logger.info(f"[模式3] 发现意向评论: {intent_comment['text']}")
                    
                    # 步骤4：发送自定义楼中楼回复
                    logger.info("[模式3] 步骤4：发送自定义楼中楼回复")
                    if self.mode3_replies:
                        reply_text = random.choice(self.mode3_replies)
                        if self._send_reply_to_comment(intent_comment['node'], reply_text):
                            result['reply_sent'] = True
                            result['reply_text'] = reply_text
                            logger.info(f"[模式3] 楼中楼回复发送成功: {reply_text}")
                            self.db.update_interaction(video_id, "comment")
                        else:
                            logger.warning("[模式3] 楼中楼回复发送失败")
                    else:
                        logger.warning("[模式3] 未配置自定义楼中楼回复，跳过")
                else:
                    logger.info("[模式3] 未发现意向评论")
            else:
                logger.warning("[模式3] 未配置意向关键词，跳过识别")
            
            # 关闭评论区
            self._close_comment_section()
            
        except Exception as e:
            logger.error(f"[模式3] 执行异常: {e}", exc_info=True)
        
        logger.info(f"[模式3] 执行完成 - 结果: {result}")
        return result
    
    def _open_comment_section(self):
        """打开评论区（复用模式2逻辑）"""
        try:
            # 确保在视频页
            if not self.task_runner._recover_to_video_page("模式3-打开评论区前"):
                return False
            
            # 打开评论区
            opened = self.task_runner.runner.run_action(OpenCommentSectionAction)
            self.task_runner._dismiss_video_context_menu_if_present()
            
            # 验证评论区是否打开
            opened_state = self.task_runner._detect_page_state()
            if not opened or opened_state not in ("comment_panel", "input_or_chat"):
                # 尝试直接检测容器
                if opened and (self.task_runner._resource_exists(L.COMMENT_CARD_CONTAINER_ID, timeout=0.5)
                               or self.task_runner._resource_exists(L.COMMENT_LIST_CONTAINER, timeout=0.5)):
                    logger.info("[模式3] 评论区已打开（容器检测通过）")
                    return True
                logger.warning(f"[模式3] 评论区未可靠打开，当前状态: {opened_state}")
                self.task_runner._recover_to_video_page("模式3-打开评论区失败后")
                return False
            
            return True
            
        except Exception as e:
            logger.error(f"[模式3] 打开评论区异常: {e}")
            return False
    
    def _send_main_comment(self, comment_text):
        """发送主评论
        
        Args:
            comment_text: 评论文本
            
        Returns:
            bool: 是否发送成功
        """
        try:
            # 检查防风控限额
            if not self.anti.can_do('comment'):
                logger.warning("[模式3] 评论限额已满，跳过主评论")
                return False
            
            # 发送评论
            commented = self.task_runner.runner.run_action(PostCommentAction, comment_text)
            return commented
            
        except Exception as e:
            logger.error(f"[模式3] 发送主评论异常: {e}")
            return False
    
    def _find_intent_comment(self):
        """在评论区查找包含意向关键词的评论
        
        Returns:
            dict: {'node': 评论节点, 'text': 评论文本} 或 None
        """
        try:
            from dy.actions.commenting import _find_bottom_edit_text
            
            # 获取当前屏幕可见的评论
            device = self.task_runner.runner.device
            
            # 使用 XPath 查找评论文本节点
            xpath = f'//*[@resource-id="{L.COMMENT_CARD_CONTAINER_ID}"]//android.widget.TextView'
            text_nodes = device.xpath(xpath).all()
            
            if not text_nodes:
                # 兜底：使用通用评论文本 XPath
                text_nodes = device.xpath(L.COMMENT_TEXT_XPATH).all()
            
            # 遍历评论，查找包含意向关键词的
            for node in text_nodes:
                text = node.info.get('text', '')
                if not text or len(text) < 2:
                    continue
                
                # 检查是否包含任一意向关键词
                for keyword in self.mode3_intent_keywords:
                    if keyword in text:
                        logger.info(f"[模式3] 匹配到意向关键词 '{keyword}' 在评论: {text}")
                        return {'node': node, 'text': text}
            
            return None
            
        except Exception as e:
            logger.error(f"[模式3] 查找意向评论异常: {e}")
            return None
    
    def _send_reply_to_comment(self, comment_node, reply_text):
        """向指定评论发送楼中楼回复
        
        Args:
            comment_node: 评论节点
            reply_text: 回复文本
            
        Returns:
            bool: 是否发送成功
        """
        try:
            from dy.actions.commenting import (
                _click_node_center,
                _find_bottom_edit_text,
                _set_text_to_input,
                _send_text_from_focused_input,
                _close_comment_input_if_open,
            )
            from dy.anti_detection import HumanSleep
            
            device = self.task_runner.runner.device
            
            # 点击评论节点，触发回复 UI
            logger.info("[模式3] 点击评论节点触发回复 UI")
            _click_node_center(device, comment_node)
            HumanSleep.sleep(custom_range=(0.8, 1.5))
            
            # 验证回复 UI 是否出现
            has_reply_hint = any(
                device(text=hint).exists(timeout=0.3)
                for hint in ("回复", "回复评论", "举报", "不感兴趣")
            )
            has_edit_text = _find_bottom_edit_text(device, timeout=0.8) is not None
            
            if not (has_reply_hint or has_edit_text):
                logger.warning("[模式3] 未触发回复 UI")
                return False
            
            # 发送回复
            logger.info(f"[模式3] 发送楼中楼回复: {reply_text}")
            sent = _send_text_from_focused_input(device, reply_text, "模式3楼中楼回复")
            
            # 关闭输入框
            _close_comment_input_if_open(device, reply_text)
            
            return sent
            
        except Exception as e:
            logger.error(f"[模式3] 发送楼中楼回复异常: {e}")
            return False
    
    def _close_comment_section(self):
        """关闭评论区"""
        try:
            from dy.actions.commenting import _close_comment_input_if_open
            
            device = self.task_runner.runner.device
            
            # 关闭输入框
            _close_comment_input_if_open(device)
            
            # 检查评论区是否仍打开
            comment_panel_open = (
                device(resourceId=L.COMMENT_LIST_CONTAINER).exists(timeout=0.2) or
                device(resourceId=L.COMMENT_CARD_CONTAINER_ID).exists(timeout=0.2)
            )
            
            if comment_panel_open:
                logger.info("[模式3] 关闭评论区")
                device.press("back")
                HumanSleep.sleep(custom_range=(0.5, 1.0))
            
            # 恢复到视频页
            self.task_runner._recover_to_video_page("模式3-关闭评论区后")
            
        except Exception as e:
            logger.error(f"[模式3] 关闭评论区异常: {e}")
