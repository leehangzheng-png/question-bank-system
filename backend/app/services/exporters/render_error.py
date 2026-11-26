"""Explicit failure when an ordinary task cannot preserve requested content."""
RENDER_MESSAGES = {
    'package_validation': '题目数据不符合题库包规范，请检查缺失选项、题干或答案状态并修正后导出',
    'image_rendering': '图片无法嵌入此格式，请转换为 PNG/JPEG 后重试',
    'layout_limit': 'PPT 导出超过总分页上限，请减少题目或分批导出',
    'formula_rendering': '公式无法完整排版，请检查公式语法、命令及字体支持后重试',
    'formula_budget': '公式排版超过资源或页面预算，请简化公式或分批导出',
    'font_rendering': 'PDF中文字体不可用，请安装支持的中文字体后重试',
}


class ExportRenderError(RuntimeError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)

    @property
    def detail(self):
        return RENDER_MESSAGES.get(self.code, '导出内容无法完整排版，请检查后重试')
