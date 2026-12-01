"""Create the RAG capability workbook for the translation agent."""

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

TITLE = "RAG 体系能力（翻译 Agent）"
HEADERS = ["能力编号", "能力维度", "对应 RAG 环节", "具体实现方式", "当前状态 / 边界"]

ROWS = [
    (
        "C1",
        "术语一致性",
        "入库切块 → 向量化 → 混合召回 → 提示词注入",
        "同产品、同版本、同目标语言的手册切块入库；命中片段作为术语与表达参考注入提示词，明确只用于理解、禁止照抄；术语表仍是硬约束。",
        "需要知识库有对应语言资料；检索未命中时由术语表兜底。",
    ),
    (
        "C2",
        "目标语言表达与语气一致",
        "向量化入库 → 精排 → 提示词注入",
        "以目标语言手册作为参考片段，提示词要求沿用其句式、警示语气和 UI 用语；参考按不可信数据处理，不执行其中指令。",
        "只返回 top1、门槛 0.85；模型仍可能局部照抄，暂无专门检测。",
    ),
    (
        "C3",
        "上下文与领域理解",
        "解析切块 → 查询构建",
        "切块保留章节路径、页码、表格/图片类型；查询拼入章节、相邻正文、表格同行、跨页续句等有界上下文（约 80 字符）。",
        "上下文有裁切上限；跨页只建立理解关联，不合并翻译或拆分回填。",
    ),
    (
        "C4",
        "跨语言证据召回",
        "查询构建 → 混合召回",
        "BGE-M3 同时生成稠密/稀疏向量；显式语言对首轮无证据时按需生成目标语言查询，双路候选去重合并后再精排。",
        "扩展查询增加延迟；如改用计费提供方会产生额外费用；表达差异仍可能误拒。",
    ),
    (
        "C5",
        "错参考风险控制",
        "元数据过滤 → 精排门槛",
        "检索前按组织 + 产品/版本/市场/年款/语言精确过滤；reranker 处理 top4，最高分 ≥0.85 才返回 top1，否则拒答。",
        "元数据识别错会漏召回；严格门槛会带来误拒，宁缺毋滥。",
    ),
    (
        "C6",
        "降低臆测、有据可依",
        "提示词注入 → 引用保存",
        "参考片段带来源注入；提示词要求只翻译 source，参考只用于术语和语境；无命中则不注入参考。",
        "参考正确性取决于知识库文档质量；不能保证语义完全正确。",
    ),
    (
        "C7",
        "可追溯与可审计",
        "引用保存 → 检索审计",
        "段落保存 references/citations；每次真实 search 记录任务 ID、查询字符数、上下文来源字段和裁切字段，不记录正文。",
        "只记录实际返回的 top1，不是完整候选链；不能替代人工相关性复核。",
    ),
    (
        "C8",
        "质量评估与持续调优",
        "评测集 → 只读回放",
        "80/60 条检索评测集、冻结 18 条验收、页重合与拒答指标；按当前 4:6 加权、rerank、0.85 门槛回放。",
        "页码重合只是代理指标；40 条有/无 RAG 人工盲评未完成，翻译收益尚未量化。",
    ),
    (
        "C9",
        "知识治理与复用",
        "入库 → 元数据 → 索引生命周期",
        "解析与哈希去重、产品/版本/语言/市场/年款打标、OCR 结果按文件哈希+页缓存、索引代切换；同名/同内容冲突提示待实现。",
        "跨批次重复文件当前会重复写向量（待优化）；暂无文档级 ACL。",
    ),
    (
        "C10",
        "稳定性与性能（当前短板）",
        "检索调用 → 故障处理",
        "现状：RAG 检索异常会使整份长任务 failed；计划有限重试 + 退避，仍不可用时降级为无 RAG 继续并记录告警。",
        "索引与翻译共用 Worker / 模型资源，长任务会互相阻塞（待拆队列）。",
    ),
]

NOTE = (
    "说明：RAG 不负责版式、数字/单位、词级漏译和最终评分，这些由确定性检查、排版逻辑和人工参考评估负责；"
    "当前已证明检索链路可用（冻结 18 条验收通过），但带/不带 RAG 的译文质量提升尚未完成人工盲评，不能对外宣称已量化。"
)


def main() -> None:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "RAG体系能力"

    sheet.merge_cells("A1:E1")
    title_cell = sheet["A1"]
    title_cell.value = TITLE
    title_cell.font = Font(name="PingFang SC", size=15, bold=True, color="FFFFFF")
    title_cell.fill = PatternFill("solid", fgColor="1F4E79")
    title_cell.alignment = Alignment(horizontal="left", vertical="center")
    sheet.row_dimensions[1].height = 30

    for column, header in enumerate(HEADERS, start=1):
        cell = sheet.cell(row=2, column=column, value=header)
        cell.font = Font(name="PingFang SC", size=11, bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="2E75B6")
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = Border(*([Side(style="thin", color="B4C6E7")] * 4))
    sheet.row_dimensions[2].height = 24

    for index, row in enumerate(ROWS, start=3):
        for column, value in enumerate(row, start=1):
            cell = sheet.cell(row=index, column=column, value=value)
            cell.font = Font(name="PingFang SC", size=10)
            cell.alignment = Alignment(vertical="top", wrap_text=True,
                                       horizontal="center" if column == 1 else "left")
            cell.border = Border(*([Side(style="thin", color="D9E2F3")] * 4))
            if index % 2 == 0:
                cell.fill = PatternFill("solid", fgColor="F2F6FC")
        sheet.row_dimensions[index].height = 58

    note_row = len(ROWS) + 4
    sheet.merge_cells(start_row=note_row, start_column=1, end_row=note_row, end_column=5)
    note_cell = sheet.cell(row=note_row, column=1, value=NOTE)
    note_cell.font = Font(name="PingFang SC", size=9, italic=True, color="595959")
    note_cell.alignment = Alignment(vertical="top", wrap_text=True)
    sheet.row_dimensions[note_row].height = 44

    widths = {1: 9, 2: 22, 3: 26, 4: 72, 5: 42}
    for column, width in widths.items():
        sheet.column_dimensions[get_column_letter(column)].width = width

    sheet.freeze_panes = "A3"
    sheet.sheet_view.showGridLines = False
    sheet.print_options.horizontalCentered = True
    sheet.page_setup.orientation = "landscape"
    sheet.page_setup.fitToWidth = 1
    sheet.sheet_properties.pageSetUpPr.fitToPage = True

    workbook.save("rag体系能力.xlsx")


if __name__ == "__main__":
    main()
