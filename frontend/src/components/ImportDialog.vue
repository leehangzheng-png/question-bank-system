<template>
  <el-dialog v-model="dialogVisible" title="导入题目" width="800px" destroy-on-close>
    <div class="import-meta-row" style="display: flex; gap: 12px; margin-bottom: 12px">
      <label style="flex: 1">导入科目
        <el-select v-model="currentSubjectId" aria-label="导入科目" placeholder="沿用文件科目；文本/文档请选择" clearable filterable
          :disabled="fileImporting || smartImporting || docImporting" @visible-change="loadMetaForImport">
          <el-option v-for="s in subjectList" :key="s.id" :label="s.name" :value="s.id" />
        </el-select>
      </label>
      <label style="flex: 1">导入标签
        <el-select v-model="selectedTagIds" aria-label="导入标签" placeholder="选择标签" multiple clearable filterable
          :disabled="fileImporting || smartImporting || docImporting" @visible-change="loadMetaForImport">
          <el-option v-for="t in tagList" :key="t.id" :label="t.name" :value="t.id" />
        </el-select>
      </label>
    </div>
    <ImportQuestionEditor v-if="reviewTarget" :question="reviewTarget" :source="reviewSource" :image-error="reviewImageError"
      @close="reviewTarget = null" @save="saveLocalReview" />
    <!-- Tabs -->
    <el-tabs v-model="activeTab">
      <!-- === 文件导入 === -->
      <el-tab-pane label="文件导入" name="file">
        <div class="import-meta-row" style="display: flex; gap: 12px; margin-bottom: 12px">
          <label style="flex: 1">去重范围
            <el-select v-model="fileDedupScope" :disabled="fileImporting">
              <el-option label="全题库" value="global" />
              <el-option label="仅同科目" value="subject" />
            </el-select>
          </label>
          <label style="flex: 1">重复题处理
            <el-select v-model="fileDuplicatePolicy" :disabled="fileImporting">
              <el-option label="跳过重复题" value="skip" />
              <el-option label="保留所选重复题" value="keep" />
            </el-select>
          </label>
        </div>
        <p class="dedup-tip">仅用于文件导入。同科目按最终目标科目查重；确认时按编辑值和实际勾选重新检查，文件内按源行顺序处理。</p>
        <div v-if="fileStep === 'upload'">
          <el-button v-if="importFile && !fileParsing" @click="handleFileUpload({ file: importFile })">重新预览原文件</el-button>
          <div class="import-meta-row" style="display: flex; gap: 12px; margin-bottom: 12px">
            <label style="flex: 1">CSV 编码
              <el-select v-model="csvEncoding" style="width: 100%">
                <el-option label="自动识别" value="auto" />
                <el-option label="UTF-8" value="utf-8" />
                <el-option label="UTF-8 BOM" value="utf-8-sig" />
                <el-option label="GBK" value="gbk" />
                <el-option label="GB18030" value="gb18030" />
              </el-select>
            </label>
            <label style="flex: 1">CSV 分隔符
              <el-select v-model="csvDelimiter" style="width: 100%">
                <el-option label="自动识别" value="auto" />
                <el-option label="逗号 (, )" value="," />
                <el-option label="制表符 (Tab)" value="&#9;" />
                <el-option label="分号 (;)" value=";" />
                <el-option label="竖线 (|)" value="|" />
              </el-select>
            </label>
          </div>
          <el-upload
            :http-request="handleFileUpload"
            :show-file-list="false"
            accept=".xlsx,.csv,.json,.docx"
            drag
          >
            <el-icon class="el-icon--upload"><UploadFilled /></el-icon>
            <div class="el-upload__text">拖拽文件到此处或<em>点击上传</em></div>
            <template #tip>
              <div class="el-upload__tip">支持 Excel (.xlsx)、CSV (.csv)、JSON (.json)、Word (.docx)；上方设置仅用于 CSV</div>
            </template>
          </el-upload>
          <div v-if="fileParsing" style="text-align: center; margin-top: 16px">
            <el-icon class="is-loading"><Loading /></el-icon> 正在解析...
          </div>
        </div>
        <div v-else-if="fileStep === 'preview'">
          <el-tag type="info">文件：{{ filePreview?.filename }}</el-tag>
          <el-alert
            v-if="filePreview?.parse_errors?.length"
            :title="`${filePreview.parse_error_count} 行/项未能解析，请核对源文件`"
            type="warning"
            :closable="false"
            style="margin-top: 12px"
          >
            <ul>
              <li v-for="issue in filePreview.parse_errors" :key="`${issue.row}:${issue.reason}`">
                第 {{ issue.row }} 行/项：{{ issue.reason }}
              </li>
            </ul>
          </el-alert>
          <el-table :data="fileQuestions" max-height="350" style="margin-top: 12px">
            <el-table-column label="导入" width="65">
              <template #default="{ row }"><el-checkbox v-model="row.selected" :aria-label="`选择第 ${row.row} 行`" /></template>
            </el-table-column>
            <el-table-column label="#" width="50">
              <template #default="{ row }">{{ row.row || row.index }}</template>
            </el-table-column>
            <el-table-column label="题目" min-width="200">
              <template #default="{ row }"><MathText :text="(row.content || '').slice(0, 60)" /></template>
            </el-table-column>
            <el-table-column label="状态" width="170">
              <template #default="{ row }">
                <el-tag v-if="row.image_error" type="danger" size="small">图片异常</el-tag>
                <el-tag v-else-if="row.uncertain && !row.answer_reviewed" type="warning" size="small">待复核</el-tag>
                <el-tag v-else-if="row.duplicate_of_row" type="warning" size="small">文件内重复（第{{ row.duplicate_of_row }}行）</el-tag>
                <el-tag v-else-if="row.is_duplicate" type="warning" size="small">库内重复</el-tag>
                <el-tag v-else type="success" size="small">有效</el-tag>
              </template>
            </el-table-column>
            <el-table-column label="复核" width="110">
              <template #default="{ row }"><el-button @click="openLocalReview(row, `文件第 ${row.row} 行/项`, row.image_error)">完整复核</el-button></template>
            </el-table-column>
          </el-table>
        </div>
        <div v-else-if="fileStep === 'result'">
          <el-result
            :icon="fileResult?.fail === 0 ? 'success' : 'warning'"
            title="导入完成"
            :sub-title="`成功 ${fileResult?.success || 0} 条，失败 ${fileResult?.fail || 0} 条，跳过重复 ${fileResult?.duplicates_skipped || 0} 条`"
          />
          <el-alert v-if="fileResult?.errors?.length" title="失败题目" type="warning" :closable="false">
            <ul>
              <li v-for="item in fileResult.errors" :key="`${item.row}:${item.reason}`">第 {{ item.row }} 行/项：{{ item.reason }}</li>
            </ul>
          </el-alert>
        </div>
      </el-tab-pane>

      <!-- === AI 智能识别 === -->
      <el-tab-pane label="智能识别" name="smart">
        <div v-if="smartStep === 'input'">
          <div style="margin-bottom: 8px; color: var(--color-text-secondary); font-size: var(--text-base)">
            粘贴任意格式的题目文本，AI 自动识别题型、选项和答案。
          </div>
          <el-input
            v-model="smartText"
            type="textarea"
            :rows="10"
            :maxlength="MAX_CHARS"
            show-word-limit
            placeholder="粘贴题目文本，例如：&#10;&#10;1. 以下哪项是 Python 的数据类型？&#10;A. int  B. float  C. string  D. 以上都是&#10;答案: D&#10;&#10;2. TCP/IP 协议中，HTTP 默认端口号是____。&#10;答案: 80"
          />
          <div :class="['char-tip', { warning: charWarning }]" v-if="smartText.length > 0">
            剩余字符: {{ remainingChars }}
          </div>
          <div style="margin-top: 8px; display: flex; align-items: center; gap: 12px">
            <el-checkbox v-model="quickMode" size="small">快速录入（仅无警告且答案明确时自动导入）</el-checkbox>
          </div>
          <el-button
            type="primary"
            :loading="smartParsing"
            :disabled="smartText.trim().length < 10"
            style="margin-top: 12px; width: 100%"
            @click="doSmartParse"
          >
            🧠 AI 智能解析
          </el-button>
        </div>

        <div v-else-if="smartStep === 'preview'">
          <div style="margin-bottom: 12px">
            <el-tag type="success">识别到 {{ smartResult?.total_count || 0 }} 道题目</el-tag>
            <el-tag type="info" style="margin-left: 8px">可手动修正后导入</el-tag>
            <el-checkbox v-model="showUncertainOnly" size="small" style="margin-left: 12px" v-if="hasUncertain">
              仅显示不确定 &#9888;
            </el-checkbox>
            <el-alert
              v-if="smartResult?.warning"
              :title="smartResult.warning"
              type="warning"
              :closable="false"
              style="margin-top: 8px"
            />
          </div>
          <el-table
            ref="smartTableRef"
            :data="filteredQuestions"
            max-height="350"
            @selection-change="(rows: EditableSmartQuestion[]) => selectedQuestions = rows"
          >
            <el-table-column type="selection" width="40" />
            <el-table-column label="#" width="40">
              <template #default="{ row }">{{ row.index }}</template>
            </el-table-column>
            <el-table-column label="" width="40" align="center">
              <template #default="{ row }">
                <el-tooltip v-if="row.uncertain" content="AI 无法确定答案，建议人工复核" placement="top">
                  <span style="color: var(--color-warning); font-size: 16px; cursor: help">&#9888;</span>
                </el-tooltip>
                <span v-else style="color: var(--color-success); font-size: 12px">&#10003;</span>
              </template>
            </el-table-column>
            <el-table-column prop="type_name" label="题型" width="70" />
            <el-table-column label="题目" min-width="180">
              <template #default="{ row }">
                <div class="smart-preview-cell">
                  <div class="preview-line"><MathText :text="(row.content_full || row.content || '').slice(0, 100)" /></div>
                  <el-input v-model="row.content_full" size="small" placeholder="编辑 LaTeX 源码" />
                </div>
              </template>
            </el-table-column>
            <el-table-column label="答案" width="165">
              <template #default="{ row }">
                <el-input v-model="row.answer" size="small" />
                <el-checkbox
                  v-if="row.uncertain"
                  v-model="row.answer_reviewed"
                  label="已人工核验答案"
                  size="small"
                />
              </template>
            </el-table-column>
            <el-table-column prop="difficulty" label="难度" width="55" />
            <el-table-column label="复核" width="110">
              <template #default="{ row }"><el-button @click="openLocalReview(row, `文本第 ${row.index} 题`)">完整复核</el-button></template>
            </el-table-column>
          </el-table>
        </div>

        <div v-else-if="smartStep === 'result'">
          <el-result
            :icon="smartResult2?.fail === 0 ? 'success' : 'warning'"
            title="导入完成"
            :sub-title="`成功 ${smartResult2?.success || 0} 条`"
          />
        </div>
      </el-tab-pane>

      <!-- === 文档导入（Word/PDF 含图片） === -->
      <el-tab-pane label="文档导入" name="doc">
          <el-alert
            v-if="pendingDocSessionId"
            :title="pendingDocStatus === 'ready' ? '上次文档导入尚未完成，可安全重试' : '上次文档导入状态待确认'"
            type="warning"
            :closable="false"
            style="margin-bottom: 12px"
          />
          <div v-if="pendingDocSessionId" style="margin-bottom: 12px">
            <el-button @click="recoverPendingDoc" :disabled="docImporting">查询上次导入状态</el-button>
            <el-button v-if="pendingDocStatus === 'ready'" type="primary" @click="retryPendingDocConfirm" :disabled="docImporting">重试上次确认</el-button>
            <el-button v-if="pendingDocStatus === 'ready' && docReviewState?.status !== 'confirming'" @click="abandonPendingDoc" :disabled="docImporting">放弃上次会话</el-button>
          </div>
        <div v-if="docStep === 'upload'">
          <div style="margin-bottom: 8px; color: var(--color-text-secondary); font-size: var(--text-base)">
            上传 Word (.doc / .docx) 或 PDF，提取文字、公式和图片；扫描 PDF 使用本地 OCR，并保留原题区域图供核对。
          </div>
          <el-upload
            v-if="!pendingDocSessionId"
            :http-request="handleDocUpload"
            :show-file-list="false"
            accept=".doc,.docx,.pdf"
            drag
          >
            <el-icon class="el-icon--upload"><UploadFilled /></el-icon>
            <div class="el-upload__text">拖拽文档到此处或<em>点击上传</em></div>
            <template #tip>
              <div class="el-upload__tip">支持 .doc / .docx / .pdf，旧版 Word 自动转换后识别</div>
            </template>
          </el-upload>
          <div v-if="docParsing" style="text-align: center; margin-top: 16px">
            <el-icon class="is-loading"><Loading /></el-icon> 正在提取并识别题目，扫描文档处理可能需要约 2 分钟...
          </div>
        </div>

        <div v-else-if="docStep === 'preview'">
          <div style="margin-bottom: 12px">
            <el-tag type="success">识别到 {{ docResult?.total_count || 0 }} 道题目</el-tag>
            <el-tag type="info" style="margin-left: 8px" v-if="totalDocImages">含 {{ totalDocImages }} 张图片</el-tag>
            <el-tag v-if="docExtractionLabel" style="margin-left: 8px">{{ docExtractionLabel }}</el-tag>
            <el-tag v-if="docRecognitionLabel" type="info" style="margin-left: 8px">{{ docRecognitionLabel }}</el-tag>
            <el-tag v-if="docResult?.extraction?.formula_count" type="info" style="margin-left: 8px">保留 {{ docResult.extraction.formula_count }} 个公式</el-tag>
            <el-tag v-if="docResult?.extraction?.math_ocr" type="info" style="margin-left: 8px">数学公式 OCR：{{ docResult.extraction.math_ocr.formula_count }} 处，{{ docResult.extraction.math_ocr.formula_fallback_count }} 处需对照原图</el-tag>
            <p v-if="docResult?.extraction?.vision?.usage" class="vision-usage">
              视觉 AI：{{ docResult.extraction.vision.usage.requests }} 次请求，
              <template v-if="docResult.extraction.vision.usage.complete">输入 {{ docResult.extraction.vision.usage.input_tokens }} / 输出 {{ docResult.extraction.vision.usage.output_tokens }} tokens。</template>
              <template v-else>服务商用量数据不完整，暂不能准确计算费用。</template>
              选项裁图在本地完成。
            </p>
            <el-alert
              v-if="docWarning"
              :title="docWarning"
              type="warning"
              :closable="false"
              style="margin-top: 8px"
            />
          </div>
          <div v-if="docReviewState" class="review-summary" style="margin-bottom: 12px">
            <p>剩余 {{ docReviewState.remaining }} 题，已审核可导入 {{ docReviewState.reviewed }} 题。草稿保留至 {{ new Date(docReviewState.expires_at).toLocaleString() }}。</p>
            <p v-if="docBlockedIndices.length" class="defect-summary">
              被门禁挡下 {{ docBlockedIndices.length }} 题（题号 {{ docBlockedIndices.join('、') }}）：
              这些行不会入库，也不会被静默丢弃；原因见每行「门禁」列，改法是先看原件对应题号，补全后分批导入其余题目。
            </p>
            <p v-else class="defect-summary">没有被行级门禁挡下的题目。</p>
            <el-button @click="selectReviewed" :disabled="docImporting || docReviewState.status !== 'ready'">选择已审核题目</el-button>
            <el-button @click="refreshReviewDraft" :disabled="docImporting">重新载入草稿</el-button>
            <el-button type="danger" @click="abandonReviewDraft" :disabled="docImporting || docReviewState.status !== 'ready'">放弃剩余草稿</el-button>
          </div>
          <el-alert v-if="docQuestions.some(q => q.uncertain)" title="未审核题目暂不能入库。可查看完整题目、补全答案并人工核验，然后分批导入已审核题目。" type="warning" :closable="false" style="margin-bottom: 12px" />
          <el-table
            ref="docTable"
            :data="docQuestions"
            max-height="350"
            @selection-change="(rows: DocumentQuestionRow[]) => selectedDocQuestions = rows"
          >
            <el-table-column type="selection" width="40" :selectable="(q: DocumentQuestionRow) => !(q.defects && q.defects.length) && (!docReviewState || (!q.imported && q.answer_status === 'reviewed' && docReviewState.status === 'ready'))" />
            <el-table-column label="#" width="40">
              <template #default="{ row }">{{ row.index }}</template>
            </el-table-column>
            <el-table-column label="审核状态" width="110" align="center">
              <template #default="{ row }">
                <span v-if="docReviewState">{{ reviewLabel(row) }}</span>
                <span v-else-if="row.uncertain" style="color: var(--color-warning); font-size: 16px">&#9888;</span>
                <span v-else style="color: var(--color-success); font-size: 12px">&#10003;</span>
              </template>
            </el-table-column>
            <el-table-column label="门禁" width="86" align="center">
              <template #default="{ row }">
                <el-tooltip v-if="row.defects && row.defects.length" :content="defectText(row)" placement="top">
                  <el-tag size="small" type="warning">{{ defectShort(row) }}</el-tag>
                </el-tooltip>
                <span v-else>—</span>
              </template>
            </el-table-column>
            <el-table-column prop="type_name" label="题型" width="70" />
            <el-table-column label="题目" min-width="250">
              <template #default="{ row }">
                <div><MathText :text="(row.content_full || row.content || '').replace(/\{\{img:\d+\}\}/g, '[图片]').slice(0, 100)" /></div>
                <el-image
                  v-for="(url, i) in (row.image_urls || [])"
                  :key="i"
                  :src="docPreviewUrls.get(url) || ''"
                  style="width: 50px; height: 40px; margin-top: 4px; margin-right: 4px; border: 1px solid #ddd; border-radius: 2px; display: inline-block"
                  fit="contain"
                  :preview-src-list="docPreviewUrls.has(url) ? [docPreviewUrls.get(url)!] : []"
                />
              </template>
            </el-table-column>
            <el-table-column label="答案" width="80">
              <template #default="{ row }"><div class="doc-answer-summary"><AnswerText :answer="row.answer" :images="docFieldImages" /></div></template>
            </el-table-column>
            <el-table-column label="核对" width="125">
              <template #default="{ row }"><el-button link type="primary" @click="docDetail = row">查看完整题目</el-button></template>
            </el-table-column>
          </el-table>
          <div v-if="docResult?.unassigned_image_urls?.length" style="margin-top: 12px">
            <p>未归属题目的源图片（{{ docResult.unassigned_image_urls.length }} 张）</p>
            <p v-if="docReviewState">打开目标题目的“查看完整题目”，点击“编辑并审核”分配图片。</p>
            <el-image v-for="url in docResult.unassigned_image_urls" :key="url" :src="docPreviewUrls.get(url) || ''"
              style="width: 90px; height: 65px; margin-right: 8px" fit="contain"
              :preview-src-list="docPreviewUrls.has(url) ? [docPreviewUrls.get(url)!] : []" />
          </div>
        </div>

        <div v-else-if="docStep === 'result'">
          <el-result
            :icon="docResult2?.fail === 0 ? 'success' : 'warning'"
            title="导入完成"
            :sub-title="`成功 ${docResult2?.success || 0} 条，包含图片`"
          />
        </div>
      </el-tab-pane>
    </el-tabs>

    <template #footer>
      <!-- 文件导入按钮 -->
      <template v-if="activeTab === 'file'">
        <el-button v-if="fileStep === 'preview'" :disabled="fileImporting" @click="returnFilePreview">返回</el-button>
        <el-button @click="dialogVisible = false">取消</el-button>
        <el-button v-if="fileStep === 'preview'" type="primary" @click="doFileConfirm" :loading="fileImporting" :disabled="!fileQuestions.some(q => q.selected)">
          确认导入
        </el-button>
      </template>

      <!-- 文档导入按钮 -->
      <template v-if="activeTab === 'doc'">
        <el-button v-if="docStep === 'preview'" :disabled="docImporting" @click="returnDocPreview">返回</el-button>
        <el-button v-if="docReviewState" @click="dialogVisible = false">保留草稿并关闭</el-button>
        <el-button v-else @click="dialogVisible = false">取消</el-button>
        <el-button
          v-if="docStep === 'preview'"
          type="primary"
          @click="doDocConfirm"
          :loading="docImporting"
          :disabled="selectedDocQuestions.length === 0 || selectedDocQuestions.some(q => q.uncertain || q.imported) || (docReviewState !== null && docReviewState.status !== 'ready')"
        >
          确认导入（{{ selectedDocQuestions.length }} 条）
        </el-button>
      </template>

      <!-- 智能识别按钮 -->
      <template v-if="activeTab === 'smart'">
        <el-button v-if="smartStep === 'preview'" :disabled="smartImporting" @click="returnSmartPreview">返回修改</el-button>
        <el-button @click="dialogVisible = false">取消</el-button>
        <el-button
          v-if="smartStep === 'preview'"
          type="primary"
          @click="doSmartConfirm"
          :loading="smartImporting"
          :disabled="selectedQuestions.length === 0"
        >
          确认导入（{{ selectedQuestions.length }} 条）
        </el-button>
      </template>
    </template>
  </el-dialog>
  <el-dialog v-model="docDetailVisible" title="完整题目与原图" width="800px" append-to-body>
    <div v-if="docDetail">
      <InlineQuestionText :text="docDetail.content_full || docDetail.content" :images="docFieldImages" />
      <div v-for="(option, index) in docDetail.options || []" :key="index" class="doc-option" style="margin-top: 8px">
        <InlineQuestionText :text="option" :images="docFieldImages" />
      </div>
      <p>答案：</p>
      <AnswerText data-testid="document-answer" :answer="docDetail.answer" :images="docFieldImages" />
      <p v-if="reviewDetail">{{ reviewLabel(reviewDetail) }}</p>
      <div v-if="docDetail.explanation"><p>解析 / 来源核对</p><InlineQuestionText :text="docDetail.explanation" :images="docFieldImages" /></div>
      <template v-if="!docDetailHasMarkers">
        <p v-if="docDetail.image_urls?.length">题目及解析原图（点击放大核对）</p>
        <el-image v-for="url in docDetail.image_urls || []" :key="url" :src="docPreviewUrls.get(url) || ''"
          fit="contain" style="max-width: 100%; max-height: 420px; margin: 6px"
          :preview-src-list="docPreviewUrls.has(url) ? [docPreviewUrls.get(url)!] : []" />
      </template>
    </div>
      <DocumentReviewEditor v-if="docEditing && reviewDetail && docReviewState" :key="`${docSessionId}:${docDetail?.index}`"
        :session-id="docSessionId" :version="docReviewState.version" :question="reviewDetail" :images="docFieldImages"
        :unassigned-image-indices="docUnassignedImageIndices"
        :disabled="docImporting || !!pendingDocSessionId || docReviewState.status !== 'ready' || reviewDetail.imported" @saved="applyReviewDraft" />
    <template #footer>
      <el-button v-if="reviewDetail && !reviewDetail.imported" @click="docEditing = true" :disabled="docImporting || docReviewState?.status !== 'ready'">编辑并审核</el-button>
      <el-button @click="docDetail = null; docEditing = false">关闭</el-button>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { ref, watch, computed, onBeforeUnmount } from 'vue'
import { ElMessage, type TableInstance } from 'element-plus'
import { UploadFilled, Loading } from '@element-plus/icons-vue'
import {
  parseImportFile,
  confirmImport,
  smartParseText,
  smartDocParse,
  smartDocConfirm,
  getSmartDocStatus,
  cancelSmartDocImport,
  smartParseConfirm,
  type SmartParseQuestion,
  type SmartParseResponse,
  type ImportResult,
  type ImportPreview,
  type CsvImportOptions,
  type FileDedupOptions,
  getDocumentDraft,
  type DocumentReviewDraft,
  type DocumentReviewQuestion,
} from '@/api/imports'
import DocumentReviewEditor from '@/components/DocumentReviewEditor.vue'
import ImportQuestionEditor, { type ReviewQuestion } from '@/components/ImportQuestionEditor.vue'
import { useAppStore } from '@/stores/app'
import AnswerText from '@/components/AnswerText.vue'
import { buildSmartTextConfirmRequest, displayImportAnswer, answerForImport } from '@/api/smartTextConfirmPayload'
import { getSubjects } from '@/api/subjects'
import { getTags } from '@/api/tags'
import { getDocumentPreview } from '@/api/images'
import { createLatestRequest } from '@/utils/latestRequest'

const props = defineProps<{ visible: boolean }>()
const appStore = useAppStore()
const reviewTarget = ref<ReviewQuestion | null>(null)
const reviewSource = ref('')
const reviewImageError = ref<string | null>(null)
function openLocalReview(question: ReviewQuestion, source: string, imageError?: string | null) {
  reviewTarget.value = question; reviewSource.value = source; reviewImageError.value = imageError || null
}
function saveLocalReview(question: ReviewQuestion) {
  if (reviewTarget.value) Object.assign(reviewTarget.value, question, { content: question.content_full,
    type_name: ['单选题', '多选题', '判断题', '填空题', '简答题'][question.type - 1] })
  reviewTarget.value = null
}
const emit = defineEmits<{
  'update:visible': [value: boolean]
  imported: []
}>()

const dialogVisible = ref(props.visible)
const fileReads = createLatestRequest()
const docReads = createLatestRequest()
const docImageReads = createLatestRequest()
const docPreviewUrls = ref(new Map<string, string>())
const docDetail = ref<SmartParseQuestion | null>(null)
const docReviewState = ref<DocumentReviewDraft | null>(null)
const docReviewReads = createLatestRequest()
const docEditing = ref(false)
const reviewDetail = computed(() => docReviewState.value?.questions.find(q => q.index === docDetail.value?.index))
const docTable = ref<TableInstance | null>(null)
const reviewLabels = { missing: '缺少答案', pending: '待人工核验', reviewed: '已人工确认' }
// 缺陷码到文案只是翻译：判据本身在后端 preview_defects 一处，前端不再算第二套，
// 否则就回到 P2 复审抓到的「预览比写入松」那个坑。
const defectLabels: Record<string, { short: string; full: string }> = {
  choice_options_missing: {
    short: '缺选项',
    full: '缺少完整选项（选项可能是图片），需人工补全或跳过该题',
  },
}
function defectShort(row: { defects?: string[] }): string {
  return defectLabels[(row.defects || [])[0]]?.short || '需处理'
}
function defectText(row: { defects?: string[] }): string {
  return (row.defects || []).map(code => defectLabels[code]?.full || code).join('；')
}
const docBlockedIndices = computed<number[]>(() => {
  if (docReviewState.value?.blocked_indices?.length) return docReviewState.value.blocked_indices
  return docQuestions.value.filter(item => item.defects && item.defects.length).map(item => item.index)
})
function reviewLabel(q: DocumentReviewQuestion) { return q.imported ? '已导入' : reviewLabels[q.answer_status] }
const docFieldImages = computed(() => (docResult.value?.image_urls || []).map(url => docPreviewUrls.value.get(url)))
const docUnassignedImageIndices = computed(() => (docReviewState.value?.unassigned_image_urls || [])
  .map(url => docReviewState.value!.image_urls.indexOf(url)).filter(index => index >= 0))
const docDetailHasMarkers = computed(() => [docDetail.value?.content_full || docDetail.value?.content || '',
  ...(docDetail.value?.options || []), docDetail.value?.explanation || '',
  String(docDetail.value?.answer ?? '')].some(text => /\{\{img:\d+\}\}/.test(text)))
const docDetailVisible = computed({ get: () => !!docDetail.value, set: (visible: boolean) => { if (!visible) docDetail.value = null } })
function clearDocPreviews() {
  docDetail.value = null
  docEditing.value = false
  docImageReads.invalidate()
  for (const url of docPreviewUrls.value.values()) URL.revokeObjectURL(url)
  docPreviewUrls.value.clear()
}
async function loadDocPreviews(urls: string[], isWindowCurrent: () => boolean) {
  clearDocPreviews()
  const request = docImageReads.begin()
  const isCurrent = () => isWindowCurrent() && request.isCurrent()
  await Promise.all([...new Set(urls)].map(async url => {
    try {
      const response = await getDocumentPreview(url, request.signal, isCurrent)
      if (isCurrent()) docPreviewUrls.value.set(url, URL.createObjectURL(response.data))
    } catch (error) {
      // The shared client reports current failures; obsolete preview reads are silent.
    }
  }))
}
const smartReads = createLatestRequest()
const statusReads = createLatestRequest()
const metaReads = createLatestRequest()
let disposed = false
let windowGeneration = 0
function captureWindow() {
  const generation = windowGeneration
  return () => !disposed && dialogVisible.value && generation === windowGeneration
}
onBeforeUnmount(() => { disposed = true; resetImport() })
watch(() => props.visible, (val) => {
  dialogVisible.value = val
  if (val) {
    resetImport()
    currentSubjectId.value = appStore.currentSubjectId
    selectedTagIds.value = [...appStore.filterTagIds]
    void loadMetaForImport(true)
    void recoverPendingDoc().then(() => { if (!readPendingDoc()) void recoverReviewDraft() })
  }
})
watch(dialogVisible, (val) => {
  emit('update:visible', val)
  if (!val) resetImport()
}, { flush: 'sync' })

// ---- Tabs ----
const activeTab = ref('smart')

// ---- File Import ----
const fileStep = ref<'upload' | 'preview' | 'result'>('upload')
const fileParsing = ref(false)
const fileImporting = ref(false)
const filePreview = ref<ImportPreview | null>(null)
const fileQuestions = ref<(ReviewQuestion & { token: string; row: number; selected: boolean; is_duplicate: boolean; image_error?: string | null })[]>([])
const fileResult = ref<ImportResult | null>(null)
// 保留原始文件：后端 /imports/confirm 要求重新上传文件（multipart）
const importFile = ref<File | null>(null)
const csvEncoding = ref<CsvImportOptions['encoding']>('auto')
const csvDelimiter = ref<CsvImportOptions['delimiter']>('auto')
const previewCsvOptions = ref<CsvImportOptions>({ encoding: 'auto', delimiter: 'auto' })
const fileDedupScope = ref<FileDedupOptions['dedup_scope']>('global')
const fileDuplicatePolicy = ref<FileDedupOptions['duplicate_policy']>('skip')
const previewDedupOptions = ref<FileDedupOptions>({ dedup_scope: 'global', duplicate_policy: 'skip' })

function invalidateFilePolicy() {
  if (fileImporting.value) return
  fileReads.invalidate()
  filePreview.value = null
  fileQuestions.value = []
  reviewTarget.value = null
  fileStep.value = 'upload'
  fileParsing.value = false
}

async function handleFileUpload(options: { file: File }) {
  if (fileImporting.value) return
  const request = fileReads.begin()
  const isCurrent = () => !disposed && dialogVisible.value && request.isCurrent()
  fileParsing.value = true
  importFile.value = options.file
  try {
    const csvOptions = { encoding: csvEncoding.value, delimiter: csvDelimiter.value }
    const dedup: FileDedupOptions = { dedup_scope: fileDedupScope.value, duplicate_policy: fileDuplicatePolicy.value,
      subject_id: currentSubjectId.value }
    const res = await parseImportFile(options.file, csvOptions, request.signal, dedup)
    if (!isCurrent()) return
    if ((res.data.data.dedup_scope && res.data.data.dedup_scope !== dedup.dedup_scope) ||
        (res.data.data.duplicate_policy && res.data.data.duplicate_policy !== dedup.duplicate_policy)) {
      throw new Error('服务返回的去重策略不一致，请重新预览')
    }
    filePreview.value = res.data.data
    fileQuestions.value = res.data.data.items.map(q => ({ ...q, selected: dedup.duplicate_policy === 'keep' || !q.is_duplicate,
      sourceFields: { content_full: q.content_full ?? q.content, options: q.options, answer: q.answer, explanation: q.explanation },
      content_full: q.content_full ?? q.content,
      answer: displayImportAnswer(q.answer),
      answer_reviewed: false }))
    previewCsvOptions.value = csvOptions
    previewDedupOptions.value = dedup
    importFile.value = options.file
    fileStep.value = 'preview'
  } catch (e: any) {
    if (isCurrent()) ElMessage.error(e.message || '解析失败')
  } finally {
    if (isCurrent()) fileParsing.value = false
  }
}

async function doFileConfirm() {
  if (!importFile.value || !filePreview.value?.items.length || fileImporting.value) return
  const isCurrent = captureWindow()
  fileImporting.value = true
  try {
    // Freeze the successful preview's policy; final edited/selected identity is checked server-side.
    const selected = fileQuestions.value.filter(q => q.selected)
    if (!selected.length) return
    const tokens = selected.map(item => item.token)
    const res = await confirmImport(
      importFile.value,
      tokens,
      filePreview.value.format || 'auto',
      filePreview.value.source_fingerprint,
      currentSubjectId.value,
      selectedTagIds.value,
      previewCsvOptions.value,
      isCurrent,
      selected.map(q => ({ index: q.row, token: q.token, type: q.type, difficulty: q.difficulty,
        content: q.content_full, content_full: q.content_full, options: q.options,
        answer: answerForImport(q), explanation: q.explanation, answer_reviewed: Boolean(q.answer_reviewed) })),
      previewDedupOptions.value,
    )
    if (!isCurrent()) return
    fileResult.value = res.data.data
    fileStep.value = 'result'
    emit('imported')
    ElMessage.success('导入完成')
  } catch (e: any) {
    if (isCurrent()) ElMessage.error(e.message || '导入失败')
  } finally {
    if (isCurrent()) fileImporting.value = false
  }
}

// ---- Smart Import ----
const smartStep = ref<'input' | 'preview' | 'result'>('input')
const smartText = ref('')
const smartParsing = ref(false)
const smartImporting = ref(false)
const smartResult = ref<SmartParseResponse | null>(null)
const smartResult2 = ref<ImportResult | null>(null)

// 可编辑的题目列表
type EditableSmartQuestion = Omit<SmartParseQuestion, 'answer'> & { answer: string }
const editableQuestions = ref<EditableSmartQuestion[]>([])
const selectedQuestions = ref<EditableSmartQuestion[]>([])
const showUncertainOnly = ref(false)
const hasUncertain = computed(() => editableQuestions.value.some(q => q.uncertain))
const filteredQuestions = computed(() =>
  showUncertainOnly.value
    ? editableQuestions.value.filter(q => q.uncertain)
    : editableQuestions.value
)

// 科目/标签选择
const currentSubjectId = ref<number | null>(null)
const selectedTagIds = ref<number[]>([])
watch([fileDedupScope, fileDuplicatePolicy], invalidateFilePolicy, { flush: 'sync' })
watch(currentSubjectId, () => { if (fileDedupScope.value === 'subject') invalidateFilePolicy() }, { flush: 'sync' })
const subjectList = ref<{ id: number; name: string }[]>([])
const tagList = ref<{ id: number; name: string }[]>([])

// 字符限制
const MAX_CHARS = 12000
const remainingChars = computed(() => MAX_CHARS - smartText.value.length)
const charWarning = computed(() => remainingChars.value < 500)

// 快速模式
const quickMode = ref(false)

// 加载科目和标签
async function loadMetaForImport(opened: boolean) {
  if (!opened || !dialogVisible.value || disposed) return
  const request = metaReads.begin()
  const currentWindow = captureWindow()
  try {
    const [subRes, tagRes] = await Promise.all([getSubjects(request.signal), getTags(request.signal)])
    if (!currentWindow() || !request.isCurrent()) return
    subjectList.value = subRes.data.data || []
    tagList.value = tagRes.data.data || []
  } catch (error: any) {
    // Public API client reports current failures; cancellation is expected on close.
    if (currentWindow() && request.isCurrent()) console.warn('导入科目和标签读取失败', error?.message)
  }
}

async function doSmartParse() {
  if (smartText.value.trim().length < 10 || smartImporting.value) return
  const request = smartReads.begin()
  const isCurrent = () => !disposed && dialogVisible.value && request.isCurrent()
  smartParsing.value = true
  try {
    const res = await smartParseText(smartText.value, request.signal)
    if (!isCurrent()) return
    const data = res.data.data
    smartResult.value = data

    // 漏题/截断检测：识别数少于输入题号数时提示人工核对
    if (data.warning) {
      ElMessage.warning({ message: data.warning, duration: 6000, showClose: true })
    }

    // Convert to editable format
    editableQuestions.value = data.questions.map(q => ({
      ...q,
      sourceFields: { content_full: q.content_full, options: q.options, answer: q.answer, explanation: q.explanation },
      answer_reviewed: false,
      answer: displayImportAnswer(q.answer),
    }))

    // 快速模式：自动导入全部，跳过预览
    if (quickMode.value && editableQuestions.value.length > 0
        && data.mode === 'ai' && !data.warning
        && !editableQuestions.value.some(q => q.uncertain || !q.content_full.trim() || !q.answer.trim())) {
      selectedQuestions.value = [...editableQuestions.value]
      await doSmartConfirm()
    } else {
      smartStep.value = 'preview'
    }
  } catch (e: any) {
    if (isCurrent()) ElMessage.error(e.message || 'AI 解析失败，请检查 API Key 配置')
  } finally {
    if (isCurrent()) smartParsing.value = false
  }
}

async function doSmartConfirm() {
  if (selectedQuestions.value.length === 0 || !smartResult.value || smartImporting.value) return
  const isCurrent = captureWindow()
  smartImporting.value = true
  try {
    const request = buildSmartTextConfirmRequest(
      smartResult.value, selectedQuestions.value,
      currentSubjectId.value, selectedTagIds.value,
    )
    const res = await smartParseConfirm(request, isCurrent)

    if (!isCurrent()) return
    smartResult2.value = res.data.data
    smartStep.value = 'result'
    emit('imported')
    ElMessage.success(`成功导入 ${smartResult2.value?.success || 0} 条`)
  } catch (e: any) {
    if (isCurrent()) ElMessage.error(e.message || '导入失败')
  } finally {
    if (isCurrent()) smartImporting.value = false
  }
}

// ---- Doc Import ----
const docStep = ref<'upload' | 'preview' | 'result'>('upload')
const docParsing = ref(false)
const docImporting = ref(false)
const docResult = ref<SmartParseResponse | null>(null)
// The live unassigned-image section uses the durable draft; omit its initial count from recognition warnings.
const docWarning = computed(() => (docResult.value?.warning || '').split('；')
  .filter(note => !docReviewState.value || !/^有 \d+ 张未归属题目的源图片[，。]/.test(note)).join('；'))
const extractionLabels: Record<string, string> = { native_word: 'Word · 原生公式提取', local_ocr: '扫描 PDF · 本地 OCR' }
const recognitionLabels: Record<string, string> = { ai: 'AI 识别', heuristic: '规则识别', mixed: 'AI / 规则混合识别', vision_ai: '视觉 AI 校对', vision_mixed: '视觉 AI / 原内容' }
const docExtractionLabel = computed(() => extractionLabels[docResult.value?.extraction?.method || ''] || '')
const docRecognitionLabel = computed(() => recognitionLabels[docResult.value?.mode || ''] || '')
const docResult2 = ref<ImportResult | null>(null)
type DocumentQuestionRow = SmartParseQuestion & Partial<Pick<DocumentReviewQuestion, 'imported' | 'answer_status'>>
const docQuestions = ref<DocumentQuestionRow[]>([])
const docSessionId = ref('')
const pendingDocSessionId = ref('')
const pendingDocStatus = ref<'ready' | 'confirming' | ''>('')
const PENDING_DOC_KEY = 'question-bank:pending-smart-doc-confirm'

function readPendingDoc(): PendingDoc | null {
  try {
    const raw = sessionStorage.getItem(PENDING_DOC_KEY)
    if (!raw) return null
    const value = JSON.parse(raw)
    if ((value.subjectId != null && (!Number.isInteger(value.subjectId) || value.subjectId <= 0))
        || (value.tagIds !== undefined && (!Array.isArray(value.tagIds) || !value.tagIds.every((n: unknown) => Number.isInteger(n) && (n as number) > 0)))
        || typeof value.sessionId !== 'string' || !/^[0-9a-f]{12,32}$/.test(value.sessionId)
        || !Array.isArray(value.indices) || !value.indices.every((n: unknown) => Number.isInteger(n) && (n as number) > 0)
        || (value.requestId !== undefined && (!/^[0-9a-f]{32}$/.test(value.requestId) || !Number.isInteger(value.version) || value.version < 1))) {
      sessionStorage.removeItem(PENDING_DOC_KEY)
      return null
    }
    return value
  } catch {
    sessionStorage.removeItem(PENDING_DOC_KEY)
    return null
  }
}

async function recoverPendingDoc() {
  if (!dialogVisible.value || disposed || docImporting.value) return
  const request = statusReads.begin()
  const pending = readPendingDoc()
  if (!pending) return
  const currentWindow = captureWindow()
  const isCurrent = () => currentWindow() && request.isCurrent()
  pendingDocStatus.value = ''
  pendingDocSessionId.value = pending.sessionId
  activeTab.value = 'doc'
  try {
    if (pending.requestId) {
      const state = (await getDocumentDraft(pending.sessionId, request.signal)).data.data
      if (!isCurrent() || !matchesPendingDoc(pending)) return
      if (state.batches[pending.requestId]?.status !== 'completed'
          && state.status !== 'ready' && state.status !== 'confirming') {
        sessionStorage.removeItem(PENDING_DOC_KEY)
        if (savedReviewSession() === pending.sessionId) localStorage.removeItem(reviewStorageKey())
        pendingDocSessionId.value = ''; pendingDocStatus.value = ''; docSessionId.value = ''
        returnDocPreview()
        ElMessage.warning('上次确认的草稿已过期或被放弃，请核对导入历史后重新上传')
        return
      }
      docSessionId.value = pending.sessionId
      applyReviewDraft(state)
      void loadDocPreviews(state.image_urls, isCurrent)
      pendingDocStatus.value = state.status === 'confirming' && !state.retry_allowed ? 'confirming' : 'ready'
      if (state.batches[pending.requestId]?.status === 'completed') {
        const response = await smartDocConfirm(pending.sessionId, pending.indices, pending.subjectId ?? null, pending.tagIds || [], isCurrent, { version: pending.version!, requestId: pending.requestId })
        if (isCurrent()) await finishDocImportResult(response.data.data, pending)
      }
      return
    }
    const status = (await getSmartDocStatus(pending.sessionId, request.signal)).data.data
    if (!isCurrent() || !matchesPendingDoc(pending)) return
    const confirmed = status.confirmation
    if (confirmed && (JSON.stringify(confirmed.selected_indices) !== JSON.stringify(pending.indices)
        || confirmed.subject_id !== (pending.subjectId ?? null) || JSON.stringify([...confirmed.tag_ids].sort((a,b) => a-b)) !== JSON.stringify([...(pending.tagIds || [])].sort((a,b) => a-b)))) {
      sessionStorage.removeItem(PENDING_DOC_KEY)
      pendingDocSessionId.value = ''
      ElMessage.error('上次会话使用了不同的确认参数，请核对导入历史')
      return
    }
    if (status.status === 'completed' && status.result) {
      showDocImportResult(status.result, pending)
    } else if (status.status === 'ready' || status.status === 'confirming') {
      pendingDocStatus.value = status.status
    } else {
      sessionStorage.removeItem(PENDING_DOC_KEY)
      pendingDocSessionId.value = ''
    }
  } catch {
    if (isCurrent() && matchesPendingDoc(pending)) pendingDocStatus.value = ''
  }
}

async function retryPendingDocConfirm() {
  const pending = readPendingDoc()
  if (!pending || docImporting.value || pendingDocStatus.value !== 'ready') return
  statusReads.invalidate()
  const isCurrent = captureWindow()
  docImporting.value = true
  try {
    const res = await smartDocConfirm(pending.sessionId, pending.indices, pending.subjectId ?? null, pending.tagIds || [], isCurrent,
      pending.version && pending.requestId ? { version: pending.version, requestId: pending.requestId } : undefined)
    if (isCurrent()) await finishDocImportResult(res.data.data, pending)
  } catch (e: any) {
    if (!isCurrent() || !matchesPendingDoc(pending)) return
    ElMessage.error(e.message || '重试失败，请查询导入状态')
    docImporting.value = false
    await recoverPendingDoc()
  } finally {
    if (isCurrent()) docImporting.value = false
  }
}

async function abandonPendingDoc() {
  const pending = readPendingDoc()
  if (!pending || pendingDocStatus.value !== 'ready' || docImporting.value) return
  const isCurrent = captureWindow()
  statusReads.invalidate()
  docImporting.value = true
  try {
    await cancelSmartDocImport(pending.sessionId)
    if (!isCurrent() || !matchesPendingDoc(pending)) return
    sessionStorage.removeItem(PENDING_DOC_KEY)
    pendingDocSessionId.value = ''
    pendingDocStatus.value = ''
    docSessionId.value = ''
    if (pending.requestId) {
      if (savedReviewSession() === pending.sessionId) localStorage.removeItem(reviewStorageKey())
      docImporting.value = false
      returnDocPreview()
    }
  } catch (e: any) {
    if (!isCurrent() || !matchesPendingDoc(pending)) return
    ElMessage.error(e.message || '会话状态已变化，请先查询状态')
    docImporting.value = false
    await recoverPendingDoc()
  } finally {
    if (isCurrent()) docImporting.value = false
  }
}
const selectedDocQuestions = ref<DocumentQuestionRow[]>([])
const totalDocImages = computed(() => {
  const urls = new Set<string>()
  docQuestions.value.forEach(q => q.image_urls?.forEach(u => urls.add(u)))
  return urls.size
})

async function handleDocUpload(options: { file: File }) {
  if (docImporting.value || pendingDocSessionId.value) return
  clearDocPreviews()
  void discardDocSession()
  const request = docReads.begin()
  const isCurrent = () => !disposed && dialogVisible.value && request.isCurrent()
  docParsing.value = true
  try {
    const res = await smartDocParse(options.file, isCurrent)
    const data = res.data.data
    if (!isCurrent()) {
      if (data.session_id) void releaseDocSession(data.session_id)
      return
    }
    docResult.value = data
    docQuestions.value = data.questions || []
    docSessionId.value = data.session_id || ''
    docStep.value = 'preview'
    void loadDocPreviews([...docQuestions.value.flatMap(q => q.image_urls || []), ...(data.unassigned_image_urls || [])], captureWindow())
    if (data.review_available && docSessionId.value) {
      keepReviewDraft(docSessionId.value)
      await refreshReviewDraft()
    }
    if (data.warning) {
      ElMessage.warning({ message: data.warning, duration: 6000, showClose: true })
    }
  } catch (e: any) {
    if (isCurrent()) ElMessage.error(e.message || '文档解析失败')
  } finally {
    if (isCurrent()) docParsing.value = false
  }
}

type PendingDoc = { sessionId: string; indices: number[]; subjectId?: number | null; tagIds?: number[]; version?: number; requestId?: string }

function matchesPendingDoc(pending: PendingDoc) {
  const stored = readPendingDoc()
  return stored?.sessionId === pending.sessionId
    && stored.requestId === pending.requestId
    && JSON.stringify(stored.indices) === JSON.stringify(pending.indices)
}

async function doDocConfirm() {
  if (!docSessionId.value || selectedDocQuestions.value.length === 0 || docImporting.value) return
  const pending: PendingDoc = {
    sessionId: docSessionId.value,
    subjectId: currentSubjectId.value, tagIds: [...selectedTagIds.value],
    indices: selectedDocQuestions.value.map(q => q.index).sort((a, b) => a - b),
    ...(docReviewState.value ? { version: docReviewState.value.version, requestId: crypto.randomUUID().replace(/-/g, '') } : {}),
  }
  const isCurrent = captureWindow()
  statusReads.invalidate()
  sessionStorage.setItem(PENDING_DOC_KEY, JSON.stringify(pending))
  pendingDocSessionId.value = pending.sessionId
  docImporting.value = true
  try {
    const res = await smartDocConfirm(pending.sessionId, pending.indices, pending.subjectId ?? null, pending.tagIds || [], isCurrent,
      pending.version && pending.requestId ? { version: pending.version, requestId: pending.requestId } : undefined)
    if (isCurrent()) await finishDocImportResult(res.data.data, pending)
  } catch (e: any) {
    if (!isCurrent() || !matchesPendingDoc(pending)) return
    const statusCode = e?.response?.status
    if (statusCode >= 400 && statusCode < 500) {
      if (pending.requestId) {
        sessionStorage.removeItem(PENDING_DOC_KEY)
        pendingDocSessionId.value = ''; pendingDocStatus.value = ''
        await refreshReviewDraft()
      }
      ElMessage.error(e.message || '导入失败')
      return
    }
    try {
      if (pending.requestId) { docImporting.value = false; await recoverPendingDoc(); return }
      const status = (await getSmartDocStatus(pending.sessionId)).data.data
      if (!isCurrent() || !matchesPendingDoc(pending)) return
      const confirmed = status.confirmation
      const sameSelection = confirmed
        && JSON.stringify(confirmed.selected_indices) === JSON.stringify(pending.indices)
        && confirmed.subject_id === (pending.subjectId ?? null) && JSON.stringify([...confirmed.tag_ids].sort((a,b) => a-b)) === JSON.stringify([...(pending.tagIds || [])].sort((a,b) => a-b))
      if (status.status === 'completed' && status.result && sameSelection) {
        showDocImportResult(status.result, pending)
      } else if (status.status === 'confirming') {
        ElMessage.warning('文档仍在确认中，请稍后重试；不会重复写入')
      } else {
        ElMessage.error(e.message || '导入失败')
      }
    } catch {
      if (isCurrent() && matchesPendingDoc(pending)) ElMessage.error(e.message || '导入状态暂不可查询，请保留页面稍后重试')
    }
  } finally {
    if (isCurrent()) docImporting.value = false
  }
}

function showDocImportResult(result: ImportResult, pending: PendingDoc) {
  if (!matchesPendingDoc(pending)) return
  sessionStorage.removeItem(PENDING_DOC_KEY)
  pendingDocSessionId.value = ''
  pendingDocStatus.value = ''
  docResult2.value = result
  docSessionId.value = ''
  docStep.value = 'result'
  emit('imported')
  ElMessage.success(`文档导入成功：${result.success} 条`)
}

async function releaseDocSession(sessionId: string) {
  if (readPendingDoc()?.sessionId === sessionId || savedReviewSession() === sessionId) return
  try {
    await cancelSmartDocImport(sessionId, true)
  } catch (error: any) {
    // Only ready sessions are cancellable; the server owns expiry and confirming sessions.
    if (![400, 404].includes(error?.response?.status)) console.warn('文档暂存会话回收失败', error?.message)
  }
}

async function discardDocSession() {
  const sessionId = docSessionId.value
  if (!sessionId || docImporting.value || readPendingDoc()?.sessionId === sessionId) return
  docSessionId.value = ''
  await releaseDocSession(sessionId)
}

function returnDocPreview() {
  if (docImporting.value) return
  clearDocPreviews()
  docReads.invalidate()
  docReviewReads.invalidate()
  docReviewState.value = null
  void discardDocSession()
  docResult.value = null
  docQuestions.value = []
  selectedDocQuestions.value = []
  docStep.value = 'upload'
}

function returnFilePreview() {
  if (fileImporting.value) return
  fileReads.invalidate()
  filePreview.value = null
  importFile.value = null
  fileStep.value = 'upload'
}

function returnSmartPreview() {
  if (smartImporting.value) return
  smartReads.invalidate()
  smartResult.value = null
  editableQuestions.value = []
  selectedQuestions.value = []
  smartStep.value = 'input'
}


// Only session identifiers are kept locally; edited questions and receipts live on the server.
function reviewStorageKey() {
  try { return `question-bank:document-review:${JSON.parse(localStorage.getItem('auth_user') || '{}').id || 'unknown'}` }
  catch { return 'question-bank:document-review:unknown' }
}
function savedReviewSession() { return localStorage.getItem(reviewStorageKey()) || '' }
function keepReviewDraft(sessionId: string) { localStorage.setItem(reviewStorageKey(), sessionId) }
function applyReviewDraft(state: DocumentReviewDraft) {
  if (state.session_id !== docSessionId.value) return
  const detailIndex = docDetail.value?.index
  docReviewState.value = state
  docQuestions.value = state.questions
  selectedDocQuestions.value = []
  if (detailIndex) docDetail.value = state.questions.find(q => q.index === detailIndex) || null
  docResult.value = { ...(docResult.value || { total_count: state.questions.length, questions: [] }),
    questions: state.questions, session_id: state.session_id, image_urls: state.image_urls, image_count: state.image_count,
    unassigned_image_urls: state.unassigned_image_urls || [] }
  docStep.value = 'preview'
}
function selectReviewed() {
  docTable.value?.clearSelection()
  for (const q of docReviewState.value?.questions || []) {
    if (q.answer_status === 'reviewed' && !q.imported && !(q.defects && q.defects.length)) {
      docTable.value?.toggleRowSelection(q, true)
    }
  }
}
async function refreshReviewDraft() {
  if (!docSessionId.value) return
  const sid = docSessionId.value, request = docReviewReads.begin(), windowCurrent = captureWindow()
  const current = () => windowCurrent() && request.isCurrent() && docSessionId.value === sid
  try {
    const state = (await getDocumentDraft(sid, request.signal)).data.data
    if (current()) applyReviewDraft(state)
  } catch (error: any) { if (current()) ElMessage.error(error.message || '草稿载入失败，请重试') }
}
async function recoverReviewDraft() {
  const sid = savedReviewSession()
  if (!/^[0-9a-f]{12,32}$/.test(sid) || !dialogVisible.value || disposed) return
  activeTab.value = 'doc'; docSessionId.value = sid
  await refreshReviewDraft()
  if (docSessionId.value !== sid || !dialogVisible.value) return
  if (['expired', 'cancelled', 'completed'].includes(docReviewState.value?.status || '')) {
    localStorage.removeItem(reviewStorageKey())
    if (docReviewState.value?.status !== 'completed') ElMessage.warning('保存的草稿已过期或被放弃，请重新上传')
    return
  }
  if (docReviewState.value) void loadDocPreviews(docReviewState.value.image_urls, captureWindow())
}
async function abandonReviewDraft() {
  const sid = docSessionId.value, current = captureWindow()
  if (!sid || docImporting.value) return
  docImporting.value = true
  try {
    await cancelSmartDocImport(sid)
    if (!current() || docSessionId.value !== sid) return
    localStorage.removeItem(reviewStorageKey())
    docReviewState.value = null; docSessionId.value = ''; docImporting.value = false; returnDocPreview()
  } catch (error: any) { if (current()) ElMessage.error(error.message || '无法放弃草稿') }
  finally { if (current()) docImporting.value = false }
}
async function finishDocImportResult(result: ImportResult, pending: PendingDoc) {
  if (!pending.requestId) { showDocImportResult(result, pending); return }
  const current = captureWindow()
  const state = (await getDocumentDraft(pending.sessionId)).data.data
  if (!current() || !matchesPendingDoc(pending)) return
  sessionStorage.removeItem(PENDING_DOC_KEY)
  pendingDocSessionId.value = ''; pendingDocStatus.value = ''
  docSessionId.value = pending.sessionId; applyReviewDraft(state)
  if (state.remaining === 0) {
    localStorage.removeItem(reviewStorageKey()); docSessionId.value = ''; docStep.value = 'result'; docResult2.value = result
  } else keepReviewDraft(pending.sessionId)
  emit('imported'); ElMessage.success(`已导入 ${result.success} 题，剩余 ${state.remaining} 题继续审核`)
}

// ---- Reset ----
function resetImport() {
  windowGeneration++
  clearDocPreviews()
  fileReads.invalidate()
  docReads.invalidate()
  smartReads.invalidate()
  statusReads.invalidate()
  metaReads.invalidate()
  void discardDocSession()
  fileStep.value = 'upload'
  fileParsing.value = false
  fileImporting.value = false
  filePreview.value = null
  fileQuestions.value = []
  fileDedupScope.value = 'global'
  fileDuplicatePolicy.value = 'skip'
  reviewTarget.value = null
  fileResult.value = null
  importFile.value = null

  smartStep.value = 'input'
  smartText.value = ''
  smartParsing.value = false
  smartImporting.value = false
  smartResult.value = null
  smartResult2.value = null
  editableQuestions.value = []
  selectedQuestions.value = []
  showUncertainOnly.value = false
  currentSubjectId.value = null
  selectedTagIds.value = []
  quickMode.value = false

  docReviewReads.invalidate()
  docReviewState.value = null
  docEditing.value = false
  docStep.value = 'upload'
  docParsing.value = false
  docImporting.value = false
  docResult.value = null
  docResult2.value = null
  docQuestions.value = []
  docSessionId.value = ''
  pendingDocSessionId.value = ''
  pendingDocStatus.value = ''
  selectedDocQuestions.value = []
}
watch(activeTab, (_tab, previous) => {
  if (previous === 'file') { fileReads.invalidate(); fileParsing.value = false }
  if (previous === 'smart') { smartReads.invalidate(); smartParsing.value = false }
  if (previous === 'doc') { docReads.invalidate(); docReviewReads.invalidate(); docParsing.value = false; statusReads.invalidate() }
}, { flush: 'sync' })
</script>

<style scoped>
.dedup-tip { color: var(--color-text-secondary); font-size: var(--text-sm); line-height: 1.5; }
.smart-preview-cell .preview-line {
  font-size: var(--text-base); line-height: 1.4; max-height: 40px; overflow: hidden; margin-bottom: 2px;
}
.smart-preview-cell .preview-line :deep(.katex) { font-size: 0.9em; }
.char-tip { font-size: var(--text-sm); color: var(--color-text-tertiary); margin-top: 4px; }
.char-tip.warning { color: var(--color-warning); }
.import-meta-row { display: flex; align-items: center; gap: 12px; }
.doc-answer-summary { max-height: 96px; overflow: hidden; }
</style>
