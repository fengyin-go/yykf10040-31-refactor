<template>
  <section class="page">
    <header class="page-head">
      <div>
        <h2>证据清册</h2>
        <p class="page-desc">工序验收、竣工移交的确认回执固化成的原办理；现场签收与真正采用的证据版本都在这里核对。</p>
      </div>
      <div class="page-actions">
        <button class="btn" data-testid="reload-ledgers" type="button" @click="reload">刷新</button>
      </div>
    </header>

    <p v-if="state === 'error'" role="alert">证据清册暂时无法读取。 <button class="btn" @click="reload">重试</button></p>
    <p v-else-if="state === 'loading'" role="status">正在读取证据清册…</p>

    <div v-if="state === 'ready'" class="table-scroll"><table class="data-table">
      <thead>
        <tr>
          <th>清册</th>
          <th>来源</th>
          <th>验收证据</th>
          <th>报告证据</th>
          <th>清册版本</th>
          <th>签收状态</th>
          <th>当前有效</th>
          <th>移交采用</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="row in rows" :key="row.id" :data-testid="`ledger-${row.id}`">
          <td>{{ row.id }}</td>
          <td>{{ row.source_module === 'completion' ? '竣工移交' : '工序验收' }} #{{ row.source_entry_id }}</td>
          <td>{{ evidenceLabel(row.inspection) }}</td>
          <td>{{ evidenceLabel(row.report) }}</td>
          <td>{{ row.ledger_version }}<span v-if="row.signoff_version"> / 签收 {{ row.signoff_version }}</span></td>
          <td>{{ row.signature_state }}</td>
          <td>{{ row.current ? '有效' : (row.stale_reason || '已失效') }}</td>
          <td>{{ row.adopted ? `已采用（移交 #${row.adopted_by}）` : '—' }}</td>
        </tr>
        <tr v-if="!rows.length">
          <td colspan="8" class="empty-state">暂无证据清册，先凭确认回执取出。</td>
        </tr>
      </tbody>
    </table></div>

    <p class="status-legend">
      有效验收待办：{{ todoCount }} 条
      <span v-if="errorMessage" class="error-text">{{ errorMessage }}</span>
    </p>
  </section>
</template>

<script setup lang="ts">
import { onMounted, ref } from 'vue'

import { fetchJson } from '@/api/client'

type EvidenceRef = {
  entry_id: number
  version: number
  label: string
}

type LedgerRow = {
  id: number
  source_module: string
  source_entry_id: number
  ledger_version: number
  signoff_version: number | null
  signature_state: string
  status: string
  current: boolean
  stale_reason: string | null
  adopted: boolean
  adopted_by?: number
  inspection: EvidenceRef | null
  report: EvidenceRef | null
}

const rows = ref<LedgerRow[]>([])
const todoCount = ref(0)
const errorMessage = ref('')
const state = ref<'loading' | 'ready' | 'error'>('loading')

function evidenceLabel(item: EvidenceRef | null): string {
  return item ? `#${item.entry_id} v${item.version}` : '—'
}

async function reload() {
  state.value = 'loading'
  errorMessage.value = ''
  try {
    const payload = await fetchJson<{ items: LedgerRow[] }>('/api/evidence-ledgers')
    rows.value = payload.items
    const todos = await fetchJson<{ items: { status: string }[] }>('/api/evidence-todos')
    todoCount.value = todos.items.filter((item) => item.status === '有效').length
    state.value = 'ready'
  } catch (error) {
    state.value = 'error'
    errorMessage.value = error instanceof Error ? error.message : '证据清册读取失败'
  }
}

onMounted(reload)
</script>
