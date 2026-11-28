<template>
  <section class="page">
    <header class="page-head">
      <div>
        <h2>改期协作视图</h2>
        <p class="page-desc">
          按航次核对改期授权回执的权限归属：换约或代理交接后，谁还能继续办理、哪些申请未办妥及接续方。
        </p>
      </div>
    </header>

    <form class="filter-bar" @submit.prevent="load">
      <label class="filter-item">
        <span>航次编号</span>
        <input v-model="voyageRef" data-testid="voyage-ref" placeholder="如 V16" />
      </label>
      <button class="btn primary" data-testid="load-status" type="submit">查看改期权限</button>
    </form>

    <p v-if="errorMessage" class="error-text" data-testid="status-error">{{ errorMessage }}</p>

    <template v-if="status">
      <div class="stat-row">
        <article class="stat-card">
          <span class="stat-label">航次 / 状态</span>
          <strong class="stat-value">{{ status.航次编号 }}</strong>
          <span class="page-desc">{{ status.航次状态 }} · 计划离港 {{ status.计划离港 || '—' }}</span>
        </article>
        <article class="stat-card">
          <span class="stat-label">当前承租方（改期权限归属）</span>
          <strong class="stat-value">{{ status.当前承租方 || '无' }}</strong>
          <span class="page-desc">改期回执：{{ status.改期回执 || '—' }}</span>
        </article>
        <article class="stat-card">
          <span class="stat-label">仍可办理的办理人</span>
          <strong class="stat-value">{{ status.可继续办理.length }}</strong>
          <span class="page-desc">
            {{ status.可继续办理.map((item) => `${item.办理人}（${item.回执编号}）`).join('、') || '暂无' }}
          </span>
        </article>
      </div>

      <h3 class="section-title">改期授权回执</h3>
      <table class="data-table" data-testid="receipt-table">
        <thead>
          <tr>
            <th>回执编号</th><th>承租方</th><th>办理人</th><th>改期至</th>
            <th>状态</th><th>接续方</th><th>当前承租方</th><th>能否继续办理</th><th>说明</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="item in status.回执" :key="item.回执编号" :data-testid="`receipt-${item.回执编号}`">
            <td>{{ item.回执编号 }}</td>
            <td>{{ item.承租方 }}</td>
            <td>{{ item.办理人 }}</td>
            <td>{{ item.改期至 }}</td>
            <td>{{ item.状态 }}</td>
            <td>{{ item.接续方 || '—' }}</td>
            <td>{{ item.当前承租方 || '无' }}</td>
            <td :class="item.可办理 === '可办理' ? 'ok-text' : 'error-text'">{{ item.可办理 }}</td>
            <td>{{ item.说明 }}</td>
          </tr>
          <tr v-if="!status.回执.length">
            <td colspan="9" class="empty-state">该航次暂无改期授权回执</td>
          </tr>
        </tbody>
      </table>

      <h3 class="section-title">已办妥的改期（保留原授权）</h3>
      <table class="data-table" data-testid="completed-table">
        <thead>
          <tr><th>回执编号</th><th>原承租方</th><th>实际办理人</th><th>改期至</th></tr>
        </thead>
        <tbody>
          <tr v-for="item in status.已办妥改期" :key="item.回执编号">
            <td>{{ item.回执编号 }}</td>
            <td>{{ item.承租方 }}</td>
            <td>{{ item.办理人 }}</td>
            <td>{{ item.改期至 }}</td>
          </tr>
          <tr v-if="!status.已办妥改期.length">
            <td colspan="4" class="empty-state">该航次尚无已办妥的改期</td>
          </tr>
        </tbody>
      </table>
    </template>
  </section>
</template>

<script setup lang="ts">
import { onMounted, ref } from 'vue'

import { fetchJson } from '@/api/client'

type ReceiptState = {
  回执编号: string
  承租方: string
  办理人: string
  改期至: string
  状态: string
  接续方: string
  当前承租方: string
  可办理: string
  说明: string
}

type RescheduleStatus = {
  航次编号: string
  航次状态: string
  计划离港: string
  当前承租方: string
  改期回执: string
  已办妥改期: { 回执编号: string; 承租方: string; 办理人: string; 改期至: string }[]
  回执: ReceiptState[]
  可继续办理: { 办理人: string; 回执编号: string }[]
}

const voyageRef = ref('V16')
const status = ref<RescheduleStatus | null>(null)
const errorMessage = ref('')

async function load() {
  errorMessage.value = ''
  if (!voyageRef.value.trim()) {
    errorMessage.value = '请填写航次编号'
    return
  }
  try {
    status.value = await fetchJson<RescheduleStatus>(
      `/api/voyage/${encodeURIComponent(voyageRef.value.trim())}/reschedule-status`,
    )
  } catch (error) {
    status.value = null
    errorMessage.value = error instanceof Error ? error.message : '改期权限读取失败'
  }
}

onMounted(load)
</script>
