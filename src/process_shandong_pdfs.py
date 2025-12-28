"""
山东电力市场PDF数据提取管道

此模块提供了一个健壮的数据提取管道，用于从PDF报告中提取表格数据。
包含错误处理、数据验证和进度跟踪功能。
"""

import os
import re
import glob
import logging
from datetime import datetime, timedelta
from typing import Optional, Dict, List, Tuple
import warnings
import pandas as pd
import pdfplumber
from tqdm import tqdm

from src import config

warnings.filterwarnings("ignore")

# ================= 配置日志 =================

# 确保日志目录存在
config.LOG_DIR.mkdir(parents=True, exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
    handlers=[
        logging.FileHandler(config.LOG_DIR / 'pdf_processing.log', encoding='utf-8'),
        logging.StreamHandler()
    ]
)
logger = logging.getLogger(__name__)


# ================= 自定义异常 =================

class ValidationError(Exception):
    """数据验证失败时抛出的异常"""
    pass


# ================= 辅助函数 =================

def ensure_directory_exists(directory: str) -> None:
    """确保目录存在，如果不存在则创建"""
    if not os.path.exists(directory):
        os.makedirs(directory, exist_ok=True)


def extract_date_from_filename(filename: str) -> Optional[datetime]:
    """从文件名中提取日期"""
    match = re.search(r"(\d{4}-\d{2}-\d{2})", filename)
    if match:
        try:
            return datetime.strptime(match.group(1), "%Y-%m-%d")
        except ValueError:
            return None
    return None


# ================= 正则提取辅助方法 =================

class RegexExtractor:
    """正则表达式提取逻辑的辅助类"""
    
    @staticmethod
    def extract_numbers_from_text(text: str) -> List[float]:
        """从文本中提取所有合理的电价数值"""
        if not text:
            return []
        # 提取所有数字
        matches = re.findall(r"-?\d+\.?\d*", text)
        valid_nums = []
        for m in matches:
            try:
                val = float(m)
                # 过滤掉 1-24 的小时序号（通常电价不会刚好是整数1到24，除非是地板价）
                # 这是一个启发式规则：如果是整数且在1-24之间，极大概率是序号
                if val.is_integer() and 1 <= int(val) <= 24:
                    continue
                # 过滤掉年份和过大的数字
                if val > 5000: 
                    continue
                valid_nums.append(val)
            except:
                continue
        return valid_nums
    
    @staticmethod
    def extract_load_peak(text: str) -> Optional[float]:
        """提取最高用电负荷"""
        match = re.search(r"最高用电负荷\D*(\d+\.?\d*)", text)
        if match:
            try:
                return float(match.group(1))
            except ValueError:
                pass
        return None
    
    @staticmethod
    def extract_solar_peak(text: str) -> Optional[float]:
        """提取光伏峰值"""
        # 优先尝试带单位的精确匹配
        solar_match = re.search(r"光伏\D*?(\d+\.?\d*)\s*万千瓦", text)
        if not solar_match:
            # 放宽匹配：光伏 后面若干非数字字符内的第一个数字（允许跨行）
            solar_match = re.search(r"光伏[^\d]{0,30}(\d+\.?\d*)", text, re.DOTALL)
        if solar_match:
            try:
                return float(solar_match.group(1))
            except ValueError:
                pass
        return None
    
    @staticmethod
    def extract_wind_peak(text: str) -> Optional[float]:
        """提取风电峰值"""
        wind_match = re.search(r"风电\D*(\d+\.?\d*)\s*万千瓦", text)
        if wind_match:
            try:
                return float(wind_match.group(1))
            except ValueError:
                pass
        return None
    
    @staticmethod
    def extract_external_peak(text: str) -> Optional[float]:
        """提取跨省区送电峰值"""
        external_match = re.search(r"跨省区送电\D*(\d+\.?\d*)", text)
        if external_match:
            try:
                return float(external_match.group(1))
            except ValueError:
                pass
        return None
    
    @staticmethod
    def extract_mlt_avg_price_from_text(text: str) -> Optional[float]:
        """从文本中提取中长期加权均价（备用方案）"""
        if "合计" in text or "表1" in text or "表 1" in text:
            patterns = [
                r"合计[^。\n]{0,100}?(\d{3}\.?\d{0,2})\s*元",
                r"加权均价[^。\n]{0,50}?(\d{3}\.?\d{0,2})",
                r"合计[^。\n]*?合计[^。\n]{0,100}?(\d{3}\.?\d{0,2})",
            ]
            for pattern in patterns:
                match = re.search(pattern, text, re.DOTALL)
                if match:
                    try:
                        val = float(match.group(1))
                        if 100 < val < 1000:
                            return val
                    except (ValueError, IndexError):
                        continue
        return None


# ================= ReportParser 类 =================

class ReportParser:
    """处理单个PDF报告的解析器"""
    
    def __init__(self, pdf_path: str):
        self.pdf_path = pdf_path
        self.filename = os.path.basename(pdf_path)
        self.regex_extractor = RegexExtractor()
    
    def parse(self) -> Dict:
        """
        解析PDF文件并提取数据
        
        Returns:
            Dict: 包含提取数据的字典
            
        Raises:
            ValidationError: 如果提取的数据不符合要求
            Exception: 如果PDF文件损坏或无法读取
        """
        report_date = extract_date_from_filename(self.filename)
        if not report_date:
            raise ValidationError(f"无法从文件名中提取日期: {self.filename}")
        
        try:
            with pdfplumber.open(self.pdf_path) as pdf:
                # 1. 提取日前电价
                da_prices = self._extract_da_prices(pdf)
                
                # 2. 提取实时电价
                rt_prices = self._extract_rt_prices(pdf)
            
            # 3. 提取其他特征
            mlt_price = self._extract_mlt_avg_price()
            peaks = self._extract_peaks()
            
            result = {
                "report_date": report_date,
                "da_prices": da_prices,
                "rt_prices": rt_prices,
                "mlt_avg_price": mlt_price,
                **peaks
            }
            
            # 验证提取的数据
            self._validate_extracted_data(result)
            
            return result
            
        except ValidationError:
            raise
        except Exception as e:
            logger.error(f"解析PDF时出错 {self.filename}: {e}")
            raise
    
    def _extract_da_prices(self, pdf) -> Optional[List[float]]:
        """提取日前市场用电侧小时级电价"""
        return self._extract_prices_smart(pdf, "日前市场用电侧小时级电价")
    
    def _extract_rt_prices(self, pdf) -> Optional[List[float]]:
        """提取实时市场用电侧小时级电价"""
        for i, page in enumerate(pdf.pages):
            text = page.extract_text() or ""
            anchor_y = None

            # 优先搜索"实时市场用电侧小时"作为锚点
            anchor_keywords = [
                "实时市场用电侧小时",
                "实时市场用电侧小时级",
                "（二）实时市场用电侧小时级电价",
                "(二)实时市场用电侧小时级电价",
                "实时市场用电侧小时级电价",
            ]
            
            for keyword in anchor_keywords:
                try:
                    results = page.search(keyword)
                    if results:
                        first = results[0]
                        if isinstance(first, dict):
                            anchor_y = first.get("bottom", first.get("top", first.get("y1", page.height * 0.5)))
                        elif isinstance(first, tuple) and len(first) >= 4:
                            anchor_y = first[3]
                        else:
                            anchor_y = page.height * 0.5
                        break
                except Exception:
                    continue
            
            # 如果search找不到，尝试在文本中查找
            if anchor_y is None:
                for keyword in anchor_keywords:
                    if keyword in text:
                        anchor_y = page.height * 0.6
                        break

            # 若仍然找不到锚点，则跳过该页
            if anchor_y is None:
                continue

            # 当前页裁剪
            top = anchor_y
            crop_h = 320
            if top + crop_h > page.height:
                crop_h = page.height - top
            if crop_h <= 0:
                continue

            crop_box = (0, top, page.width, min(top + crop_h, page.height))
            try:
                curr_text = page.crop(crop_box).extract_text()
                nums_curr = self.regex_extractor.extract_numbers_from_text(curr_text)
            except Exception:
                nums_curr = []

            # 若当前页已经有足够的 24 个值，直接返回
            if 24 <= len(nums_curr) <= 40:
                return nums_curr[:24]

            # 跨页拼接：下一页顶部
            nums_next = []
            if i + 1 < len(pdf.pages):
                next_page = pdf.pages[i + 1]
                try:
                    next_crop = next_page.crop((0, 0, next_page.width, 400))
                    next_text = next_crop.extract_text()
                    nums_next = self.regex_extractor.extract_numbers_from_text(next_text)
                except Exception:
                    nums_next = []

            # 情况1：数据几乎全在下一页
            if 24 <= len(nums_next) <= 40:
                return nums_next[:24]

            # 情况2：上下页拼接
            combined = nums_curr + nums_next
            if len(combined) >= 24:
                return combined[:24]

        return None
    
    def _extract_prices_smart(self, pdf, anchor_text: str) -> Optional[List[float]]:
        """
        智能提取价格：
        1. 遍历页面寻找锚点（表头）。
        2. 如果找到，先在当前页锚点下方找。
        3. 如果当前页没找到完整24个数据（可能跨页了），自动去下一页顶部找。
        """
        # 准备多个锚点文本变体
        anchor_variants = [
            anchor_text,
            anchor_text.replace("（", "(").replace("）", ")"),
            anchor_text.replace("(", "（").replace(")", "）"),
        ]
        
        for i, page in enumerate(pdf.pages):
            anchor_found = False
            anchor_bottom = None
            page_text = page.extract_text() or ""
            
            # 方法1：使用 search() 查找锚点（更精确）
            for variant in anchor_variants:
                try:
                    results = page.search(variant)
                    if results:
                        # page.search() 可能返回不同的格式
                        if isinstance(results[0], dict):
                            anchor = results[0]
                            anchor_bottom = anchor.get('bottom', anchor.get('top', anchor.get('y1', 0)))
                        elif isinstance(results[0], tuple):
                            # 如果是元组，可能是 (x0, top, x1, bottom)
                            anchor_bottom = results[0][3] if len(results[0]) > 3 else results[0][1] if len(results[0]) > 1 else 0
                        else:
                            anchor_bottom = page.height * 0.6
                        anchor_found = True
                        break
                except Exception:
                    continue
            
            # 方法2：如果search找不到，尝试在文本中查找
            if not anchor_found:
                for variant in anchor_variants:
                    if variant in page_text:
                        anchor_found = True
                        anchor_bottom = page.height * 0.6
                        break
            
            if not anchor_found:
                continue
            
            # 尝试A：在当前页锚点下方提取
            top = anchor_bottom if anchor_bottom else 0
            crop_h = 300
            if top + crop_h > page.height:
                crop_h = page.height - top
            
            if crop_h <= 0:
                continue
                
            crop_box = (0, top, page.width, min(top + crop_h, page.height))
            try:
                current_page_text = page.crop(crop_box).extract_text()
                nums_current = self.regex_extractor.extract_numbers_from_text(current_page_text)
            except Exception:
                nums_current = []

            # 如果当前页已经凑够了 24 个（且不超过太多），直接返回
            if 24 <= len(nums_current) <= 35:
                return nums_current[:24]
                
            # 尝试B：跨页提取 (Cross-Page Stitching)
            if i + 1 < len(pdf.pages):
                next_page = pdf.pages[i + 1]
                try:
                    next_page_crop = next_page.crop((0, 0, next_page.width, 400))
                    next_page_text = next_page_crop.extract_text()
                    nums_next = self.regex_extractor.extract_numbers_from_text(next_page_text)
                except Exception:
                    nums_next = []
                
                # 组合策略
                if 24 <= len(nums_next) <= 35:
                    return nums_next[:24]
                
                # 数据断裂，合并
                combined = nums_current + nums_next
                seen = set()
                unique_combined = []
                for num in combined:
                    if num not in seen:
                        seen.add(num)
                        unique_combined.append(num)
                
                if len(unique_combined) >= 24:
                    return unique_combined[:24]
                elif len(combined) >= 20:
                    return combined[:24]

        return None
    
    def _extract_mlt_avg_price(self) -> Optional[float]:
        """
        提取表1合计行的加权均价（最右下方）
        注意：表1是累积的，10号以后合计行会被挤到下一页，所以需要遍历所有页面
        """
        try:
            with pdfplumber.open(self.pdf_path) as pdf:
                for page in pdf.pages:
                    text = page.extract_text() or ""
                    
                    tables = page.extract_tables()
                    for table in tables:
                        if not table:
                            continue
                        
                        # 查找包含"合计"的行
                        for row in table:
                            if not row:
                                continue
                            
                            row_str = "".join([str(x) for x in row if x])
                            if "合计" in row_str:
                                # 找到了合计行，尝试从最右侧提取数值
                                valid_values = []
                                
                                for cell in reversed(row):
                                    if not cell:
                                        continue
                                    
                                    cell_str = str(cell).strip()
                                    
                                    # 跳过包含"合计"、"总计"等明显文本的单元格
                                    if any(kw in cell_str for kw in ["合计", "总计", "平均", "行", "列", "日期"]):
                                        continue
                                    
                                    # 尝试提取数值
                                    if "加权均价" in cell_str or "加权" in cell_str:
                                        val_str = re.sub(r"[^\d\.]", "", cell_str)
                                        if val_str:
                                            try:
                                                val = float(val_str)
                                                if 100 < val < 1000:
                                                    return val
                                            except ValueError:
                                                pass
                                    
                                    # 否则尝试提取纯数值
                                    val_str = re.sub(r"[^\d\.]", "", cell_str)
                                    if val_str and len(val_str) >= 3:
                                        try:
                                            val = float(val_str)
                                            if 100 < val < 1000:
                                                valid_values.append(val)
                                        except ValueError:
                                            pass
                                
                                if valid_values:
                                    return valid_values[0]
                    
                    # 如果表格提取失败，尝试从文本中提取（备用方案）
                    result = self.regex_extractor.extract_mlt_avg_price_from_text(text)
                    if result:
                        return result
        
        except Exception as e:
            logger.debug(f"提取中长期均价时出错 {self.filename}: {e}")
        
        return None
    
    def _extract_peaks(self) -> Dict[str, Optional[float]]:
        """提取文本中的峰值特征"""
        res = {
            "load_peak": None,
            "solar_peak": None,
            "wind_peak": None,
            "external_peak": None
        }
        try:
            with pdfplumber.open(self.pdf_path) as pdf:
                full_text = "".join([p.extract_text() or "" for p in pdf.pages])
                
                res["load_peak"] = self.regex_extractor.extract_load_peak(full_text)
                res["solar_peak"] = self.regex_extractor.extract_solar_peak(full_text)
                res["wind_peak"] = self.regex_extractor.extract_wind_peak(full_text)
                res["external_peak"] = self.regex_extractor.extract_external_peak(full_text)
        except Exception as e:
            logger.debug(f"提取峰值特征时出错 {self.filename}: {e}")
        
        return res
    
    def _validate_extracted_data(self, data: Dict) -> None:
        """
        验证提取的数据是否符合要求
        
        Args:
            data: 提取的数据字典
            
        Raises:
            ValidationError: 如果必需的数据缺失
        """
        report_date = data.get("report_date")
        if not report_date:
            raise ValidationError(f"缺少报告日期: {self.filename}")
        
        # 检查日前价格（DA Price）
        da_prices = data.get("da_prices")
        if not da_prices or len(da_prices) < 20:
            raise ValidationError(
                f"日前价格数据不完整: {self.filename} "
                f"(期望至少20个值，实际{len(da_prices) if da_prices else 0}个)"
            )
        
        # 检查负荷峰值（Load Forecast）
        load_peak = data.get("load_peak")
        if load_peak is None:
            raise ValidationError(f"缺少负荷峰值数据: {self.filename}")


# ================= BatchProcessor 类 =================

class BatchProcessor:
    """批处理PDF文件的处理器"""
    
    def __init__(self, raw_pdfs_dir: str = None, output_dir: str = None):
        self.raw_pdfs_dir = raw_pdfs_dir or str(config.RAW_PDFS_DIR)
        self.output_dir = output_dir or str(config.PROCESSED_DATA_DIR)
        self.output_file = "training_dataset_fixed.csv"
        
        # 确保输出目录存在
        ensure_directory_exists(self.output_dir)
    
    def process_all(self) -> pd.DataFrame:
        """
        处理所有PDF文件并返回合并后的DataFrame
        
        Returns:
            pd.DataFrame: 合并后的数据
            
        Raises:
            FileNotFoundError: 如果输入目录不存在或没有PDF文件
        """
        logger.info(f"开始处理PDF文件...")
        logger.info(f"输入目录: {self.raw_pdfs_dir}")
        logger.info(f"输出目录: {self.output_dir}")
        logger.info(f"输出文件: {self.output_file}\n")
        
        # 查找所有PDF文件
        pdf_files = self._find_pdf_files()
        
        if not pdf_files:
            error_msg = f"在目录 {self.raw_pdfs_dir} 中未找到任何 PDF 文件"
            logger.error(error_msg)
            raise FileNotFoundError(error_msg)
        
        logger.info(f"找到 {len(pdf_files)} 个 PDF 文件\n")
        
        # 提取所有PDF数据
        all_extracted_data = self._extract_all_pdfs(pdf_files)
        
        if not all_extracted_data:
            error_msg = "没有提取到任何数据！"
            logger.error(error_msg)
            raise ValueError(error_msg)
        
        # 构建并合并DataFrame
        final_df = self._build_dataframe(all_extracted_data)
        
        # 保存结果
        self._save_dataframe(final_df)
        
        # 打印统计信息
        self._print_statistics(final_df)
        
        return final_df
    
    def _find_pdf_files(self) -> List[str]:
        """查找所有PDF文件"""
        pdf_files = sorted(glob.glob(os.path.join(self.raw_pdfs_dir, "**", "*.pdf"), recursive=True))
        if not pdf_files:
            pdf_files = sorted(glob.glob(os.path.join(self.raw_pdfs_dir, "*.pdf")))
        return pdf_files
    
    def _extract_all_pdfs(self, pdf_files: List[str]) -> Dict[datetime, Dict]:
        """
        提取所有PDF文件的数据
        
        Args:
            pdf_files: PDF文件路径列表
            
        Returns:
            Dict: {report_date: extracted_data_dict}
        """
        all_extracted_data = {}
        success_count = 0
        fail_count = 0
        
        logger.info("开始提取所有PDF数据...")
        
        for pdf_path in tqdm(pdf_files, desc="处理PDF文件", unit="文件"):
            try:
                parser = ReportParser(pdf_path)
                result = parser.parse()
                
                r_date = result["report_date"]
                all_extracted_data[r_date] = result
                success_count += 1
                
            except ValidationError as e:
                fail_count += 1
                logger.warning(f"{os.path.basename(pdf_path)} -> 验证失败: {e}")
                continue
            except Exception as e:
                fail_count += 1
                logger.warning(f"{os.path.basename(pdf_path)} -> 处理失败: {e}")
                continue
        
        logger.info(f"\n提取完成: 成功 {success_count} 个，失败 {fail_count} 个\n")
        
        return all_extracted_data
    
    def _build_dataframe(self, all_extracted_data: Dict[datetime, Dict]) -> pd.DataFrame:
        """
        构建最终的DataFrame
        
        Args:
            all_extracted_data: 提取的数据字典
            
        Returns:
            pd.DataFrame: 合并后的数据
        """
        logger.info("构建汇总表格...")
        
        # 获取所有日期并排序
        all_dates = sorted(all_extracted_data.keys())
        min_date = all_dates[0].replace(hour=0, minute=0, second=0, microsecond=0)
        max_date = all_dates[-1].replace(hour=23, minute=0, second=0, microsecond=0)
        
        logger.info(f"日期范围: {min_date.date()} 到 {max_date.date()}\n")
        
        # 存储基础数据和实时数据
        all_base_rows = []
        all_rt_update_rows = []
        
        logger.info("填充数据并检查完整性...\n")
        
        for r_date in sorted(all_extracted_data.keys()):
            res = all_extracted_data[r_date]
            
            # 填补缺失值为 None
            da = res["da_prices"] if res["da_prices"] else [None] * 24
            rt = res["rt_prices"] if res["rt_prices"] else [None] * 24
            
            # 确保列表长度为24
            if len(da) < 24:
                da.extend([None] * (24 - len(da)))
            if len(rt) < 24:
                rt.extend([None] * (24 - len(rt)))
            
            # 1. 将日前数据存入 all_base_rows（日期为 report_date）
            for hr in range(24):
                dt = r_date.replace(hour=hr, minute=0, second=0, microsecond=0)
                all_base_rows.append({
                    "datetime": dt,
                    "da_price": da[hr] if hr < len(da) else None,
                    "mlt_avg_price": res["mlt_avg_price"],
                    "load_peak": res["load_peak"],
                    "solar_peak": res["solar_peak"],
                    "wind_peak": res["wind_peak"],
                    "external_peak": res["external_peak"],
                })
            
            # 2. 将实时数据存入 all_rt_update_rows（日期为 report_date - 1）
            if res["rt_prices"]:
                prev_date = r_date - timedelta(days=1)
                for hr in range(24):
                    dt = prev_date.replace(hour=hr, minute=0, second=0, microsecond=0)
                    all_rt_update_rows.append({
                        "datetime": dt,
                        "rt_price": rt[hr] if hr < len(rt) else None,
                    })
            
            # 记录数据完整性状态
            self._log_data_completeness(r_date, res, da, rt)
        
        logger.info(f"\n数据提取完成\n")
        
        # 合并数据
        logger.info("合并数据...")
        
        df_base = pd.DataFrame(all_base_rows)
        
        if all_rt_update_rows:
            df_rt = pd.DataFrame(all_rt_update_rows)
            df_rt = df_rt.drop_duplicates(subset=["datetime"], keep="last")
            final_df = pd.merge(df_base, df_rt, on="datetime", how="left")
        else:
            final_df = df_base.copy()
            final_df["rt_price"] = None
        
        # 确保列的顺序正确
        expected_columns = [
            "datetime", "da_price", "rt_price", "mlt_avg_price",
            "load_peak", "solar_peak", "wind_peak", "external_peak"
        ]
        for col in expected_columns:
            if col not in final_df.columns:
                final_df[col] = None
        
        final_df = final_df[expected_columns]
        
        # 排序并去重
        final_df.sort_values("datetime", inplace=True)
        final_df.drop_duplicates(subset=["datetime"], keep="last", inplace=True)
        
        return final_df
    
    def _log_data_completeness(self, r_date: datetime, res: Dict, da: List, rt: List) -> None:
        """记录数据完整性状态"""
        da_valid = sum(1 for hr in range(24) if da[hr] is not None) >= 20
        rt_valid = sum(1 for hr in range(24) if rt[hr] is not None) >= 20 if rt else False
        mlt_valid = res["mlt_avg_price"] is not None
        load_valid = res.get("load_peak") is not None
        solar_valid = res.get("solar_peak") is not None
        wind_valid = res.get("wind_peak") is not None
        external_valid = res.get("external_peak") is not None
        
        status = []
        status.append("DA:OK" if da_valid else "DA:丢失")
        status.append("RT:OK" if rt_valid else "RT:丢失")
        status.append("MLT:OK" if mlt_valid else "MLT:丢失")
        status.append("Load:OK" if load_valid else "Load:丢失")
        status.append("Solar:OK" if solar_valid else "Solar:丢失")
        status.append("Wind:OK" if wind_valid else "Wind:丢失")
        status.append("External:OK" if external_valid else "External:丢失")
        
        logger.info(f"{r_date.date()} -> {' '.join(status)}")
    
    def _save_dataframe(self, df: pd.DataFrame) -> None:
        """保存DataFrame到CSV文件"""
        output_path = os.path.join(self.output_dir, self.output_file)
        df.to_csv(output_path, index=False, encoding="utf-8-sig")
        logger.info(f"数据已保存至 {output_path}")
    
    def _print_statistics(self, df: pd.DataFrame) -> None:
        """打印数据统计信息"""
        logger.info(f"\n数据统计:")
        logger.info(f"  - 总行数: {len(df)}")
        logger.info(f"  - 日前价格非空: {df['da_price'].notna().sum()}")
        logger.info(f"  - 实时价格非空: {df['rt_price'].notna().sum()}")
        logger.info(f"  - 中长期均价非空: {df['mlt_avg_price'].notna().sum()}")
        logger.info(f"  - 负荷峰值非空: {df['load_peak'].notna().sum()}")
        logger.info(f"  - 光伏峰值非空: {df['solar_peak'].notna().sum()}")
        logger.info(f"  - 风电峰值非空: {df['wind_peak'].notna().sum()}")
        logger.info(f"  - 跨省区送电峰值非空: {df['external_peak'].notna().sum()}")


# ================= 主函数 =================

def main():
    """主函数"""
    try:
        processor = BatchProcessor()
        processor.process_all()
        logger.info("处理完成！")
    except Exception as e:
        logger.error(f"处理过程中出错: {e}", exc_info=True)
        raise


if __name__ == "__main__":
    main()
