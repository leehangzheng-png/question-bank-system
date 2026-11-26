"""CSV 解析器 — 使用 csv.DictReader 解析，自动检测编码。

期望列名（大小写不敏感）:
  type / 题型, subject_id / 科目ID, difficulty / 难度,
  content / 题目内容, options / 选项, answer / 答案,
  explanation / 解析
"""

from __future__ import annotations

import csv
import io
from pathlib import Path

from loguru import logger

from app.services.parsers.base_parser import BaseParser, ParseIssue, ParseResult, ParsedQuestion

# 中文环境常见的编码检测顺序
# 注意：latin-1 对任意字节都不会解码失败，纳入探测链会把乱码"洗白"，故不纳入
_ENCODINGS = ("utf-8-sig", "utf-8", "gbk", "gb18030")


class CsvParser(BaseParser):
    """CSV 文件解析器。

    使用 csv.DictReader，自动识别表头映射。
    选项列用 | 分隔，多选答案用逗号分隔。
    """

    # 表头别名映射（所有键均转为小写进行匹配）
    COLUMN_ALIASES: dict[str, str] = {
        # 标准名 → 可能的列名
        "type": "type|题型|题目类型|qtype",
        "subject_id": "subject_id|科目id|科目|subject",
        "difficulty": "difficulty|难度|level",
        "content": "content|题目内容|题干|question|题目",
        "options": "options|选项|choices",
        "answer": "answer|答案|正确答案|correct",
        "explanation": "explanation|解析|解释|答案解析|note",
    }

    def __init__(self, delimiter: str = "auto", encoding: str = "auto") -> None:
        """初始化 CSV 解析器。

        Args:
            delimiter: 分隔符。
            encoding: 文件编码。
        """
        if delimiter not in ("auto", ",", "\t", ";", "|"):
            raise ValueError("CSV 分隔符必须为自动、逗号、制表符、分号或竖线")
        if encoding not in ("auto", *_ENCODINGS):
            raise ValueError(f"CSV 编码必须为自动或 {', '.join(_ENCODINGS)}")
        self.delimiter = delimiter
        self.encoding = encoding

    def parse(self, file_path: Path) -> list[ParsedQuestion]:
        """解析 CSV 文件，自动检测编码。

        Args:
            file_path: CSV 文件路径。

        Returns:
            题目列表。
        """
        return self.parse_with_diagnostics(file_path).questions

    def parse_with_diagnostics(self, file_path: Path) -> ParseResult:
        """解析 CSV，同时返回每个无效源行的错误。"""
        last_err = None
        encodings = _ENCODINGS if self.encoding == "auto" else (self.encoding,)
        for enc in encodings:
            try:
                return self._parse_with_encoding(file_path, enc)
            except UnicodeDecodeError as e:
                last_err = e
                continue
        if self.encoding != "auto" and last_err is not None:
            raise last_err
        raise ValueError(f"无法识别 CSV 文件编码，已尝试 {', '.join(encodings)}") from last_err

    def _parse_with_encoding(self, file_path: Path, encoding: str) -> ParseResult:
        """用指定编码解析 CSV 文件。"""
        result = ParseResult()

        with open(file_path, "r", encoding=encoding, newline="") as f:
            sample = f.read(8192)
            f.seek(0)
            delim = (self.delimiter if self.delimiter != "auto"
                     else self._detect_delimiter(sample))

            reader = csv.DictReader(f, delimiter=delim, strict=True)

            if reader.fieldnames is None:
                raise ValueError("CSV 文件没有表头行")

            col_map = self._build_column_map(reader.fieldnames)
            if "content" not in col_map.values():
                raise ValueError("CSV 表头缺少题目内容列，请检查分隔符或文件格式")

            while True:
                next_line = reader.line_num + 1
                try:
                    row = next(reader)
                except StopIteration:
                    break
                except csv.Error as exc:
                    result.errors.append(ParseIssue(next_line, f"CSV 语法错误：{exc}"))
                    break
                # DictReader 会越过空物理行；从记录结束行减去引号字段内
                # 的换行数，才能得到包含空行/多行字段时的真实起始行。
                def line_breaks(value: object) -> int:
                    if isinstance(value, list):
                        return sum(line_breaks(item) for item in value)
                    if not isinstance(value, str):
                        return 0
                    return value.count("\n") + value.count("\r") - value.count("\r\n")

                row_index = reader.line_num - sum(line_breaks(value) for value in row.values())
                if None in row or any(value is None for value in row.values()):
                    result.errors.append(ParseIssue(row_index, "CSV 列数与表头不符"))
                    continue
                try:
                    q = self._row_to_question(row, col_map, row_index)
                    if q and q.content:
                        result.questions.append(q)
                    else:
                        result.errors.append(ParseIssue(row_index, "题目内容为空"))
                except Exception as exc:
                    logger.warning("CSV 第 {} 行解析失败: {}", row_index, exc)
                    result.errors.append(ParseIssue(row_index, f"字段校验失败：{exc}"))

        return result

    def _build_column_map(self, fieldnames: list[str]) -> dict[str, str]:
        """建立实际列名 → 标准列名的映射。

        Args:
            fieldnames: CSV 表头列表。

        Returns:
            {实际列名: 标准列名}。
        """
        col_map: dict[str, str] = {}
        for actual in fieldnames:
            actual_lower = actual.strip().lower()
            for std_name, aliases in self.COLUMN_ALIASES.items():
                for alias in aliases.split("|"):
                    if alias.strip().lower() == actual_lower:
                        col_map[actual] = std_name
                        break
                if actual in col_map:
                    break
        return col_map

    def _row_to_question(
        self,
        row: dict[str, str],
        col_map: dict[str, str],
        row_index: int,
    ) -> ParsedQuestion | None:
        """将一行 CSV 数据转为 ParsedQuestion。

        Args:
            row: CSV 行数据。
            col_map: 列名映射。
            row_index: 行号。

        Returns:
            ParsedQuestion 或 None。
        """
        def get_val(std_name: str) -> str:
            for actual, mapped in col_map.items():
                if mapped == std_name:
                    return (row.get(actual) or "").strip()
            return ""

        content = get_val("content")
        if not content:
            return None

        raw_type = get_val("type")
        qtype = self.normalize_type(raw_type) if raw_type else 1

        raw_diff = get_val("difficulty")
        difficulty = self.normalize_difficulty(raw_diff) if raw_diff else 3

        raw_options = get_val("options")
        options: list[str] | None = None
        if raw_options:
            # 选项用 | 或 ; 分隔
            if "|" in raw_options:
                options = [o.strip() for o in raw_options.split("|") if o.strip()]
            elif ";" in raw_options:
                options = [o.strip() for o in raw_options.split(";") if o.strip()]
            else:
                options = [raw_options]

        raw_answer = get_val("answer")
        answer = self.normalize_answer(raw_answer, qtype)

        explanation = get_val("explanation") or None

        raw_subject = get_val("subject_id")
        subject_id = self.parse_subject_id(raw_subject)

        return ParsedQuestion(
            type=qtype,
            subject_id=subject_id,
            difficulty=difficulty,
            content=content,
            options=options,
            answer=answer,
            explanation=explanation,
            row_index=row_index,
        )

    @classmethod
    def _detect_delimiter(cls, sample: str) -> str:
        """用引号感知的首行表头映射判定分隔符，不统计数据字段字符。

        Args:
            sample: 文件样本文本。
        Returns:
            检测到的分隔符。
        """
        best: tuple[int, str] | None = None
        for delimiter in (",", "\t", ";", "|"):
            try:
                header = next(csv.reader(io.StringIO(sample, newline=""), delimiter=delimiter))
            except (csv.Error, StopIteration):
                continue
            mapped = set(cls()._build_column_map(header).values())
            if "content" not in mapped:
                continue
            score = len(mapped)
            if best is None or score > best[0]:
                best = (score, delimiter)
        if best is None:
            raise ValueError("无法识别 CSV 表头或分隔符，请手动选择分隔符并检查题目内容列")
        return best[1]
