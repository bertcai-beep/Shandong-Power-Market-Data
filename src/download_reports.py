"""从 API 下载山东电力市场日报 PDF 文件。

此模块采用两步走策略：
    1. 第一步：通过列表查询接口获取日期范围内的所有日报列表（包含 fileId 和 reportDate）
    2. 第二步：使用 fileId 构造下载链接，批量下载 PDF 文件

功能特性：
    - 自动创建保存目录
    - 支持断点续传（已存在文件自动跳过）
    - 反爬控制：每次下载后暂停
    - 网络超时自动重试机制
    - 使用标准 logging 模块记录日志
"""

import json
import logging
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

try:
    from . import config
except ImportError:
    import config


class ShandongScraper:
    """山东电力市场日报爬虫类。

    负责从山东电力市场 API 下载日报 PDF 文件。支持日期范围查询、
    批量下载、断点续传等功能。

    Attributes:
        base_url: API 基础 URL
        download_url_base: 下载接口基础 URL
        RAW_PDFS_DIR: 原始 PDF 文件存储目录
        session: requests Session 对象，配置了自动重试
        logger: 日志记录器
    """

    def __init__(
        self,
        RAW_PDFS_DIR: Optional[Path] = None,
        use_monthly_subdirs: bool = config.USE_MONTHLY_SUBDIRS,
        batch_confirm_size: int = config.BATCH_CONFIRM_SIZE,
    ) -> None:
        """初始化爬虫实例。

        Args:
            RAW_PDFS_DIR: PDF 文件保存目录，如果为 None 则使用配置文件中的默认值
            use_monthly_subdirs: 是否按月份创建子文件夹
            batch_confirm_size: 每下载多少个文件后询问用户是否继续（0 表示不询问）
        """
        # 设置目录
        self.RAW_PDFS_DIR = RAW_PDFS_DIR if RAW_PDFS_DIR else config.RAW_PDFS_DIR
        self.use_monthly_subdirs = use_monthly_subdirs
        self.batch_confirm_size = batch_confirm_size

        # 配置日志
        self._setup_logging()

        # 创建 requests Session 并配置重试策略
        self.session = self._create_session()

        # 确保保存目录存在
        self._ensure_directory_exists(self.RAW_PDFS_DIR)

    def _setup_logging(self) -> None:
        """配置日志系统，同时输出到文件和控制台。"""
        # 确保日志目录存在
        config.LOG_DIR.mkdir(parents=True, exist_ok=True)

        # 创建日志文件名（包含时间戳）
        log_file = config.LOG_DIR / f"shandong_scraper_{datetime.now().strftime('%Y%m%d_%H%M%S')}.log"

        # 配置根日志记录器
        self.logger = logging.getLogger("ShandongScraper")
        self.logger.setLevel(logging.DEBUG)

        # 避免重复添加处理器
        if self.logger.handlers:
            return

        # 文件处理器
        file_handler = logging.FileHandler(log_file, encoding="utf-8")
        file_handler.setLevel(logging.DEBUG)
        file_formatter = logging.Formatter(
            "%(asctime)s - %(name)s - %(levelname)s - %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
        file_handler.setFormatter(file_formatter)

        # 控制台处理器
        console_handler = logging.StreamHandler()
        console_handler.setLevel(logging.INFO)
        console_formatter = logging.Formatter(
            "%(asctime)s - %(levelname)s - %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
        console_handler.setFormatter(console_formatter)

        # 添加处理器
        self.logger.addHandler(file_handler)
        self.logger.addHandler(console_handler)

        self.logger.info(f"日志文件保存至: {log_file}")

    def _create_session(self) -> requests.Session:
        """创建配置了自动重试的 requests Session。

        Returns:
            配置好的 requests.Session 实例
        """
        session = requests.Session()

        # 配置重试策略
        retry_strategy = Retry(
            total=config.RETRY_COUNT,
            backoff_factor=1,
            status_forcelist=[429, 500, 502, 503, 504],
            allowed_methods=["GET", "POST"],
        )

        adapter = HTTPAdapter(max_retries=retry_strategy)
        session.mount("http://", adapter)
        session.mount("https://", adapter)

        # 设置默认请求头
        session.headers.update({"User-Agent": config.USER_AGENT})

        return session

    def _ensure_directory_exists(self, directory: Path) -> None:
        """确保目录存在，如果不存在则创建。

        Args:
            directory: 目录路径
        """
        directory.mkdir(parents=True, exist_ok=True)
        self.logger.debug(f"目录已就绪: {directory}")

    def get_menu_info(self, menu_id: Optional[str] = None) -> Optional[Dict]:
        """获取菜单信息（可选步骤）。

        根据您提供的信息，这个接口返回菜单详情，包含 viewname、infoCode 等字段。
        如果列表查询接口需要使用这些信息，可以调用此方法。

        Args:
            menu_id: 菜单 ID，如果需要的话

        Returns:
            菜单信息字典，如果失败返回 None
        """
        try:
            headers = {"Content-Type": "application/json"}

            params = {}
            if menu_id:
                params["id"] = menu_id

            response = self.session.get(
                config.MENU_INFO_API,
                params=params if params else None,
                timeout=config.REQUEST_TIMEOUT,
                headers=headers,
            )

            if response.status_code == 200:
                json_data = response.json()
                if json_data.get("status") == 0 and "data" in json_data:
                    menu_data = json_data["data"]
                    self.logger.info(f"获取菜单信息成功: {menu_data.get('label', '未知')}")
                    return menu_data
                else:
                    self.logger.warning(f"菜单信息接口返回异常: {json_data.get('message', '未知错误')}")
                    return None
            else:
                self.logger.warning(f"菜单信息接口返回状态码 {response.status_code}")
                return None
        except Exception as e:
            self.logger.warning(f"获取菜单信息失败: {e}", exc_info=True)
            return None

    def fetch_report_list(
        self,
        start_date: datetime,
        end_date: datetime,
    ) -> List[Dict[str, str]]:
        """通过列表查询接口获取日期范围内的所有日报信息。

        根据实际 API，此方法会先尝试日期范围查询，如果失败则回退到逐天查询。

        Args:
            start_date: 开始日期
            end_date: 结束日期

        Returns:
            日报列表，每个元素包含 'fileId' 和 'reportDate' 字段
            例如: [{"fileId": "xxx", "reportDate": "2025-01-01", "title": "xxx"}, ...]
        """
        if not config.BASE_URL:
            self.logger.error("BASE_URL 未配置，请检查配置文件")
            return []

        headers = {"Content-Type": "application/json"}
        all_reports = []

        # 尝试一次性查询整个日期范围
        try:
            start_str = start_date.strftime("%Y-%m-%d")
            end_str = end_date.strftime("%Y-%m-%d")

            payload = {
                "data": {
                    "operateTimeArr": [start_str, end_str],
                    "customInfoName": "",
                    "sourceName": "",
                    "marketId": "PHBSD",
                    "informationIds": config.INFORMATION_IDS,
                },
                "pageInfo": {
                    "pageSizes": [10, 20, 50, 100],
                    "pageSize": 100,
                    "pageNum": 1,
                },
            }

            while True:
                response = self.session.post(
                    config.BASE_URL,
                    json=payload,
                    timeout=config.REQUEST_TIMEOUT,
                    headers=headers,
                )

                if response.status_code != 200:
                    self.logger.warning(f"日期范围查询返回状态码 {response.status_code}")
                    break

                json_data = response.json()
                if json_data.get("status") != 0:
                    self.logger.warning(f"日期范围查询失败: {json_data.get('message', '未知错误')}")
                    break

                data = json_data.get("data", {})
                report_list = data.get("list", [])
                total = data.get("total", 0)
                page_size = payload["pageInfo"]["pageSize"]
                page_num = payload["pageInfo"]["pageNum"]

                # 解析当前页的每条记录
                for item in report_list:
                    # 从 attachment 字段中提取 fileId
                    attachment_str = item.get("attachment", "[]")
                    try:
                        attachments = json.loads(attachment_str)
                        if isinstance(attachments, list) and len(attachments) > 0:
                            file_id = attachments[0].get("id", "")
                        else:
                            file_id = ""
                    except (json.JSONDecodeError, TypeError):
                        file_id = ""

                    # 从日期字段构建日期字符串
                    fyear = item.get("fyear")
                    fmonth = item.get("fmonth")
                    fday = item.get("fday")

                    if fyear and fmonth and fday:
                        report_date = f"{fyear}-{fmonth:02d}-{fday:02d}"
                    else:
                        continue  # 跳过没有日期信息的记录

                    # 只添加在日期范围内且有效的记录
                    try:
                        item_date = datetime(fyear, fmonth, fday)
                        if start_date <= item_date <= end_date and file_id:
                            all_reports.append({
                                "fileId": file_id,
                                "reportDate": report_date,
                                "title": item.get("title", ""),
                            })
                    except (ValueError, TypeError):
                        continue

                # 判断是否还有下一页
                if total <= page_num * page_size or not report_list:
                    break

                payload["pageInfo"]["pageNum"] = page_num + 1

            if all_reports:
                self.logger.info(f"日期范围查询成功，获取 {len(all_reports)} 条有效的日报记录")
                return all_reports
            else:
                self.logger.warning("日期范围查询未获取到任何记录，回退到逐天查询模式...")
        except Exception as e:
            self.logger.warning(f"日期范围查询出错: {e}，回退到逐天查询模式...", exc_info=True)

        # 方式2：逐天查询（备用方案）
        self.logger.info("开始逐天查询...")
        current_date = start_date

        while current_date <= end_date:
            month = current_date.month
            day = current_date.day
            query_name = f"{month}月{day}日"

            try:
                payload = {
                    "data": {
                        "operateTimeArr": [],
                        "customInfoName": query_name,
                        "sourceName": "",
                        "marketId": "PHBSD",
                        "informationIds": config.INFORMATION_IDS,
                    },
                    "pageInfo": {
                        "pageSizes": [10, 20, 50, 100],
                        "pageSize": 100,
                        "pageNum": 1,
                    },
                }

                response = self.session.post(
                    config.BASE_URL,
                    json=payload,
                    timeout=config.REQUEST_TIMEOUT,
                    headers=headers,
                )

                if response.status_code == 200:
                    try:
                        json_data = response.json()

                        if json_data.get("status") != 0:
                            error_msg = json_data.get("message", "未知错误")
                            self.logger.warning(f"{query_name} 查询返回错误: {error_msg}")
                            if "参数" in error_msg or "参数错误" in error_msg:
                                self.logger.debug(f"请求 payload: {json.dumps(payload, ensure_ascii=False)}")
                                self.logger.debug(f"完整响应: {json.dumps(json_data, ensure_ascii=False, indent=2)}")
                            current_date += timedelta(days=1)
                            continue

                        data = json_data.get("data", {})
                        report_list = data.get("list", [])
                        total = data.get("total", 0)
                        page_size = payload["pageInfo"]["pageSize"]
                        page_num = payload["pageInfo"]["pageNum"]

                        while True:
                            # 解析当前页每条记录
                            for item in report_list:
                                attachment_str = item.get("attachment", "[]")
                                try:
                                    attachments = json.loads(attachment_str)
                                    if isinstance(attachments, list) and len(attachments) > 0:
                                        file_id = attachments[0].get("id", "")
                                    else:
                                        file_id = ""
                                except (json.JSONDecodeError, TypeError):
                                    file_id = ""

                                fyear = item.get("fyear")
                                fmonth = item.get("fmonth")
                                fday = item.get("fday")

                                if fyear and fmonth and fday:
                                    report_date = f"{fyear}-{fmonth:02d}-{fday:02d}"
                                else:
                                    report_date = current_date.strftime("%Y-%m-%d")

                                if file_id:
                                    all_reports.append({
                                        "fileId": file_id,
                                        "reportDate": report_date,
                                        "title": item.get("title", ""),
                                    })

                            if total <= page_num * page_size or not report_list:
                                break

                            page_num += 1
                            payload["pageInfo"]["pageNum"] = page_num
                            response = self.session.post(
                                config.BASE_URL,
                                json=payload,
                                timeout=config.REQUEST_TIMEOUT,
                                headers=headers,
                            )
                            if response.status_code != 200:
                                self.logger.warning(f"{query_name} 后续分页查询返回状态码 {response.status_code}")
                                break
                            json_data = response.json()
                            if json_data.get("status") != 0:
                                self.logger.warning(f"{query_name} 后续分页查询错误: {json_data.get('message', '未知错误')}")
                                break
                            data = json_data.get("data", {})
                            report_list = data.get("list", [])

                        if total > page_size:
                            self.logger.info(f"{query_name} 共 {total} 条记录，已通过分页全部获取")
                        elif report_list:
                            self.logger.info(f"{query_name} 查询到 {len(report_list)} 条记录")

                    except json.JSONDecodeError as e:
                        self.logger.error(f"{query_name} 解析 JSON 响应失败: {e}")
                        self.logger.debug(f"原始响应: {response.text[:500]}")
                    except Exception as e:
                        self.logger.error(f"{query_name} 处理响应时出错: {e}", exc_info=True)
                else:
                    self.logger.warning(f"{query_name} 查询返回状态码 {response.status_code}")

            except requests.exceptions.Timeout:
                self.logger.warning(f"{query_name} 查询请求超时")
            except requests.exceptions.RequestException as e:
                self.logger.warning(f"{query_name} 查询网络错误: {e}")
            except Exception as e:
                self.logger.error(f"{query_name} 查询时发生未知错误: {e}", exc_info=True)

            current_date += timedelta(days=1)

            # 每次查询后稍作延迟，避免请求过快
            if current_date <= end_date:
                time.sleep(0.5)

        self.logger.info(f"总共获取 {len(all_reports)} 条有效的日报记录")
        return all_reports

    def download_pdf(self, file_id: str, report_date: str, filepath: Path) -> bool:
        """使用 fileId 下载 PDF 文件。

        Args:
            file_id: fileId 字符串
            report_date: 报告日期（用于日志输出）
            filepath: 保存文件的完整路径

        Returns:
            下载成功返回 True，失败返回 False
        """
        download_url = f"{config.DOWNLOAD_API_BASE}?fileId={file_id}"

        try:
            response = self.session.get(
                download_url,
                timeout=config.REQUEST_TIMEOUT,
                stream=True,
            )

            if response.status_code == 200:
                # 检查是否为 PDF
                content_type = response.headers.get("Content-Type", "").lower()
                content = response.content

                if "pdf" in content_type or (len(content) >= 4 and content[:4] == b"%PDF"):
                    filepath.parent.mkdir(parents=True, exist_ok=True)
                    with open(filepath, "wb") as f:
                        f.write(content)
                    file_size = len(content)
                    self.logger.info(f"下载成功: {report_date}.pdf ({file_size / 1024:.2f} KB)")
                    return True
                else:
                    self.logger.warning(f"{report_date} 下载响应不是 PDF 格式 (Content-Type: {content_type})")
                    return False
            else:
                self.logger.warning(f"{report_date} 下载请求返回状态码 {response.status_code}")
                return False
        except requests.exceptions.Timeout:
            self.logger.warning(f"{report_date} 下载请求超时")
            return False
        except requests.exceptions.RequestException as e:
            self.logger.error(f"{report_date} 下载网络错误: {e}")
            return False
        except Exception as e:
            self.logger.error(f"{report_date} 下载时发生未知错误: {e}", exc_info=True)
            return False

    def download_all(
        self,
        start_date: Optional[datetime] = None,
        end_date: Optional[datetime] = None,
    ) -> Dict[str, int]:
        """执行完整的下载任务。

        Args:
            start_date: 开始日期，如果为 None 则使用配置的默认开始日期
            end_date: 结束日期，如果为 None 则使用今天

        Returns:
            包含统计信息的字典，键为 'downloaded', 'skipped', 'failed'
        """
        if not config.BASE_URL:
            self.logger.error("BASE_URL 未配置！")
            self.logger.error("\n请按以下步骤操作：")
            self.logger.error("1. 打开浏览器，访问山东电力市场日报查询页面")
            self.logger.error("2. 按 F12 打开开发者工具，切换到 Network 标签")
            self.logger.error("3. 在页面上选择日期范围，点击'查询'按钮")
            self.logger.error("4. 在 Network 标签中找到查询请求（通常是列表接口）")
            self.logger.error("5. 查看 Request URL 和 Request Payload（或 Form Data）")
            self.logger.error("6. 将 URL 填入配置文件中的 BASE_URL")
            return {"downloaded": 0, "skipped": 0, "failed": 0}

        # 计算日期范围
        if end_date is None:
            end_date = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
        if start_date is None:
            start_date = datetime(
                config.START_DATE_YEAR,
                config.START_DATE_MONTH,
                config.START_DATE_DAY,
            )

        self.logger.info("开始下载任务")
        self.logger.info(f"日期范围: {start_date.strftime('%Y-%m-%d')} 至 {end_date.strftime('%Y-%m-%d')}")

        # 第一步：获取日报列表
        self.logger.info("第一步：查询日报列表...")
        reports = self.fetch_report_list(start_date, end_date)

        if not reports:
            self.logger.error("未能获取到任何日报记录，请检查 API 配置")
            return {"downloaded": 0, "skipped": 0, "failed": 0}

        self.logger.info(f"获取到 {len(reports)} 条日报记录")

        # 统计信息
        downloaded = 0
        skipped = 0
        failed = 0

        # 按日期排序，保证从早到晚下载
        reports = sorted(reports, key=lambda r: str(r.get("reportDate", ""))[:10])

        # 第二步：遍历列表，下载 PDF
        self.logger.info("第二步：开始下载 PDF 文件...")

        for idx, report in enumerate(reports, start=1):
            file_id = report.get("fileId", "")
            report_date = report.get("reportDate", "")

            if not file_id:
                self.logger.warning(f"跳过无效记录（缺少 fileId）: {report}")
                failed += 1
                continue

            # 如果没有 reportDate，使用默认值
            if not report_date:
                report_date = "unknown"

            # 格式化日期字符串
            try:
                if isinstance(report_date, str):
                    if len(report_date) >= 10:
                        date_str = report_date[:10]
                    else:
                        date_str = report_date
                else:
                    date_str = str(report_date)
            except Exception:
                date_str = report_date

            # 构建文件路径
            if self.use_monthly_subdirs and len(date_str) >= 7:
                month_folder = date_str[:7]  # YYYY-MM
                target_dir = self.RAW_PDFS_DIR / month_folder
                filepath = target_dir / f"{date_str}.pdf"
            else:
                filepath = self.RAW_PDFS_DIR / f"{date_str}.pdf"

            # 检查文件是否已存在（断点续传）
            if filepath.exists():
                self.logger.info(f"{date_str}.pdf 已存在，跳过下载")
                skipped += 1
                continue

            # 下载文件
            success = self.download_pdf(file_id, date_str, filepath)

            if success:
                downloaded += 1
            else:
                failed += 1

            # 反爬控制：每次下载后暂停
            time.sleep(config.DELAY)

            # 每下载一定数量后，询问是否继续（如果启用）
            if self.batch_confirm_size > 0 and downloaded > 0 and downloaded % self.batch_confirm_size == 0:
                try:
                    answer = input(
                        f"已成功下载 {downloaded} 个文件，是否继续下载后续文件？(y/n，默认 y): "
                    ).strip().lower()
                except EOFError:
                    # 非交互环境下直接继续
                    answer = "y"
                if answer and answer not in ("y", "yes"):
                    self.logger.info("用户选择停止后续下载。")
                    break

        # 打印统计信息
        self.logger.info("=" * 50)
        self.logger.info("下载任务完成")
        self.logger.info(f"成功下载: {downloaded} 个文件")
        self.logger.info(f"跳过: {skipped} 个文件（已存在）")
        self.logger.info(f"失败: {failed} 个文件")
        self.logger.info("=" * 50)

        return {"downloaded": downloaded, "skipped": skipped, "failed": failed}

    def close(self) -> None:
        """关闭 Session，释放资源。"""
        self.session.close()
        self.logger.info("Session 已关闭")


def main() -> None:
    """主函数：执行下载任务。"""
    scraper = None
    try:
        scraper = ShandongScraper()
        scraper.download_all()
    except KeyboardInterrupt:
        if scraper:
            scraper.logger.info("用户中断下载")
    except Exception as e:
        if scraper:
            scraper.logger.error(f"发生未预期的错误: {e}", exc_info=True)
        else:
            logging.error(f"发生未预期的错误: {e}", exc_info=True)
    finally:
        if scraper:
            scraper.close()


if __name__ == "__main__":
    main()
