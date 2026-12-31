<template>
  <section aria-label="视频 AI 分析" class="overflow-hidden rounded-2xl border border-gray-100 bg-white shadow-sm">
    <div class="space-y-3 border-b border-slate-100 p-5">
      <div class="flex flex-wrap items-center justify-between gap-3">
        <h2 class="font-semibold text-slate-900">视频 AI 分析</h2>
        <p v-if="quota && user" data-testid="quota" class="text-sm text-slate-600">
          {{ quota.remaining === -1 ? 'VIP · 无每日次数限制' : '今日剩余 ' + quota.remaining + ' / ' + quota.limit + ' 次' }}
        </p>
      </div>
      <p v-if="!feature.ai" class="text-sm text-gray-500">当前部署未启用 AI 服务，仍可解析和下载视频。</p>
      <template v-else>
        <p class="text-xs text-slate-500">仅在你发起分析时提取字幕，并将分析所需文本发送给 DeepSeek。</p>
        <div class="flex flex-wrap items-center gap-3">
          <label class="text-xs font-medium text-slate-600">
            输出语言
            <select v-model="language" :disabled="status === 'running'" class="rounded-lg border border-slate-200 px-2 py-1.5">
              <option value="zh">中文</option><option value="en">英语</option><option value="ja">日本語</option><option value="ko">한국어</option><option value="original">原文语言</option>
            </select>
          </label>
          <button type="button" :disabled="status === 'running'"
            class="rounded-lg bg-blue-700 px-4 py-2 text-sm font-medium text-white disabled:bg-slate-400"
            @click="start({ language, allowAsr: feature.asr && allowAsr })">
            {{ !user ? '登录后分析' : (status === 'running' ? '分析中…' : (status === 'ready' ? '重新分析' : '开始 AI 分析')) }}
          </button>
          <button v-if="status === 'running'" type="button" class="text-sm text-blue-700 underline"
            @click="cancelSummary">取消分析</button>
        </div>
        <label v-if="feature.asr" class="flex items-center gap-2 text-xs text-slate-600">
          <input v-model="allowAsr" type="checkbox" :disabled="status === 'running'" />
          无可用字幕时，允许将音频发送给 OpenAI 转写
        </label>
      </template>
      <p v-if="status === 'running'" role="status" class="text-sm text-slate-600">
        {{ progressLabel }}<span v-if="stage?.part">（{{ stage.part }}/{{ stage.total }}）</span>
      </p>
      <p v-if="error" role="alert" class="rounded-lg bg-red-50 px-3 py-2 text-sm text-red-700">{{ error.message }}</p>
      <p v-if="notice" role="status" class="text-sm text-amber-700">{{ notice }}</p>
      <button v-if="feature.payment && (error?.code === 'QUOTA_EXHAUSTED' || chatError?.code === 'QUOTA_EXHAUSTED')"
        class="text-sm text-blue-700 underline" @click="$emit('open-vip')">查看会员方案</button>
    </div>

    <div class="grid grid-cols-4 border-b border-slate-100 bg-slate-50" role="tablist" aria-label="分析结果">
      <button v-for="(tab, i) in tabs" :id="'analysis-tab-' + tab.id" :key="tab.id" type="button"
        role="tab" aria-controls="analysis-panel" :aria-selected="active === tab.id" :tabindex="active === tab.id ? 0 : -1"
        :class="['px-1 py-3 text-sm focus-visible:outline-blue-600',
          active === tab.id ? 'bg-white font-medium text-blue-700' : 'text-slate-600']"
        @click="active = tab.id" @keydown.right.prevent="moveTab(i + 1)" @keydown.left.prevent="moveTab(i - 1)">
        {{ tab.label }}
      </button>
    </div>
    <div id="analysis-panel" role="tabpanel" :aria-labelledby="'analysis-tab-' + active" class="min-h-36 p-5">
      <template v-if="active === 'summary'">
        <MarkdownText v-if="summary" :content="summary" />
        <p v-else class="text-sm text-gray-500">分析完成后，这里会显示结构化摘要。</p>
      </template>
      <MindmapPanel v-else-if="active === 'mindmap'" :markdown="mindmap" />
      <SubtitlePanel v-else-if="active === 'subtitle'" :transcript="subtitle" :items="page" :more="nextOffset !== null"
        :busy="paging" @more="loadMore" />
      <QuestionPanel v-else v-model:question="question" :ready="!!subtitle?.transcript_id"
        :answer="answer" :busy="chatting" :error="chatError" @ask="ask(language)" @cancel="cancelChat" />
    </div>
  </section>
</template>

<script setup>
import { computed, defineAsyncComponent, nextTick, ref, watch } from 'vue'
import { useSummary } from '../composables/useSummary.js'
import MarkdownText from './analysis/MarkdownText.vue'
import SubtitlePanel from './analysis/SubtitlePanel.vue'
import QuestionPanel from './analysis/QuestionPanel.vue'

const MindmapPanel = defineAsyncComponent(() => import('./analysis/MindmapPanel.vue'))
const props = defineProps({ videoUrl: String, user: Object, feature: { type: Object, required: true } })
const emit = defineEmits(['need-login', 'open-vip'])
const {
  summary, mindmap, subtitle, page, nextOffset, quota, question, answer, error, chatError, notice,
  status, stage, chatting, paging, start, ask, loadMore, cancelSummary, cancelChat,
} = useSummary(props, emit)
const tabs = [
  { id: 'summary', label: '摘要' }, { id: 'mindmap', label: '思维导图' },
  { id: 'subtitle', label: '字幕' }, { id: 'chat', label: 'AI 问答' },
]
const labels = {
  queued: '正在排队', captions: '正在提取字幕', audio: '正在准备音频', transcription: '正在转写音频',
  chunking: '正在分段分析', merging: '正在合并要点', summarizing: '正在生成摘要', diagram: '摘要已完成，正在生成导图',
}
const active = ref('summary')
const language = ref('zh')
const allowAsr = ref(false)
const progressLabel = computed(() => labels[stage.value?.stage] || '处理中')
watch(() => props.videoUrl, () => { active.value = 'summary'; allowAsr.value = false })
function moveTab(index) {
  active.value = tabs[(index + tabs.length) % tabs.length].id
  void nextTick(() => document.getElementById('analysis-tab-' + active.value)?.focus())
}
</script>
