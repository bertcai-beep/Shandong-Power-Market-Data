"""配置文件：存储山东电力市场爬虫项目的所有配置常量。

此模块使用 pathlib 管理路径，提供了更好的跨平台兼容性。
"""

from pathlib import Path


# ==================== API 配置 ====================

# API 基础 URL（列表查询接口）
BASE_URL = "https://pmos.sd.sgcc.com.cn/px-phbsd-settlement-infpubdisclosure/unstructuredcommon/getData"

# 下载接口基础 URL
DOWNLOAD_API_BASE = "https://pmos.sd.sgcc.com.cn/px-settlement-infpubmeex/fileService/download"

# 菜单信息接口（可选）
MENU_INFO_API = "https://pmos.sd.sgcc.com.cn/px-phbsd-settlement-infpubdisclosure/common/queryMenuInfoById"


# ==================== 路径配置 ====================

# 项目根目录（基于此文件所在位置计算）
PROJECT_ROOT = Path(__file__).parent.parent

# 原始 PDF 文件存储目录
RAW_PDFS_DIR = PROJECT_ROOT / "raw_pdfs"

# 处理后的数据存储目录
PROCESSED_DATA_DIR = PROJECT_ROOT / "processed_data"

# 日志文件存储目录
LOG_DIR = PROJECT_ROOT / "logs"


# ==================== 请求配置 ====================

# User-Agent 字符串，用于模拟真实浏览器请求
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"

# 重试次数
RETRY_COUNT = 3

# 请求延迟（秒），用于反爬虫控制
DELAY = 2

# 请求超时时间（秒）
REQUEST_TIMEOUT = 30


# ==================== 其他配置 ====================

# 信息类型 ID（从 API Request Payload 中获取）
INFORMATION_IDS = ["1607d409-652e-4948-85be-2d77d7556016"]

# 是否按月份创建子文件夹
USE_MONTHLY_SUBDIRS = True

# 每下载多少个文件后询问用户是否继续（0 表示不询问，自动下载到底）
BATCH_CONFIRM_SIZE = 100

# 默认开始日期
START_DATE_YEAR = 2025
START_DATE_MONTH = 1
START_DATE_DAY = 1

