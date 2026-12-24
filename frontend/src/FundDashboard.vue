<script setup lang="ts">
import { computed, nextTick, onMounted, reactive, ref } from 'vue'
import { Icon as VanIcon, Popup as VanPopup, Switch as VanSwitch, showConfirmDialog } from 'vant'
import { timeText } from './api'
import { deliveryText } from './display'
import {
  fundApi,
  money,
  signedMoney,
  signedPct,
  type FundDashboardData,
  type FundHistoryData,
  type FundItemView,
  type FundPoolView,
  type FundSettings,
  type FundTx,
} from './fundApi'

defineProps<{ isolated?: boolean }>()

const loading = ref(false)
const refreshing = ref(false)
const sending = ref(false)
const busy = ref(false)
const error = ref('')
const note = ref('')
const data = ref<FundDashboardData | null>(null)
const history = ref<FundHistoryData | null>(null)

const activeIndex = ref(0)
const deckRef = ref<HTMLElement | null>(null)
const expandedItems = ref<Record<number, boolean>>({})

// Drawers & modals
const disciplineOpen = ref(false)
const showFullNotice = ref(false)
const historyOpen = ref(false)

const txOpen = ref(false)
const txItem = ref<FundItemView | null>(null)
const txPool = ref<FundPoolView | null>(null)
const txEditing = ref<FundTx | null>(null)
const txForm = reactive({
  direction: 'BUY' as 'BUY' | 'SELL',
  trade_date: '',
  before_cutoff: true,
  confirm_date: '',
  amount: 0,
  min_hold_days: 7,
  note: '',
  update_value: true,
})

const syncOpen = ref(false)
const syncItemRef = ref<FundItemView | null>(null)
const syncForm = reactive({ current_value: 0, cumulative_profit: 0 })

const itemOpen = ref(false)
const itemEditing = ref<FundItemView | null>(null)
const itemForm = reactive({
  pool_id: 0,
  name: '',
  fund_code: '',
  share_class: 'C' as 'A' | 'C' | 'ETF' | 'OTHER',
  proxy_etf_code: '',
  proxy_etf_name: '',
  default_hold_days: 7,
  current_value: 0,
  cumulative_profit: 0,
  notes: '',
  enabled: true,
})

const poolOpen = ref(false)
const poolEditing = ref<FundPoolView | null>(null)
const poolForm = reactive({
  name: '',
  total_budget: 2000,
  total_layers: 10,
  max_buy_layers: 8,
  safe_min_layers: 2,
  safe_max_layers: 3,
  daily_target_layers: 5,
  profit_take_ratio: 0.25,
  profit_warn_ratio: 0.225,
  base_layers: 1,
  notes: '',
  enabled: true,
})

const settingsOpen = ref(false)
const settingsForm = reactive<FundSettings>({
  notifications_enabled: true,
  report_time: '14:35',
  daily_limit: 5,
  discipline_notice: '',
})

const todayDate = computed(() => data.value?.trade_date || new Date().toISOString().slice(0, 10))
const phase = computed(() => data.value?.market_phase || (data.value?.is_trading_day ? 'TRADING' : 'HOLIDAY'))
const isClosed = computed(() => phase.value === 'CLOSED' || phase.value === 'HOLIDAY')

const phaseBadge = computed(() => {
  if (phase.value === 'TRADING') return { cls: 'live', text: `盘中 · ${data.value?.settings.report_time || '14:35'} 提醒` }
  if (phase.value === 'CLOSED') return { cls: 'closed', text: '已收盘 · 明日操作' }
  if (phase.value === 'PRE_OPEN') return { cls: 'pre', text: '盘前 · 待开盘' }
  return { cls: 'closed', text: '休市 · 上日收盘' }
})

const latestQuoteTime = computed(() => {
  const times: string[] = []
  for (const p of data.value?.pools || []) {
    for (const it of p.items) {
      if (it.quote.fetched_at) times.push(it.quote.fetched_at)
    }
  }
  times.sort()
  return times.length ? times[times.length - 1] : null
})

function pnlClass(v: number | null | undefined) {
  if (v == null || Math.abs(v) < 0.005) return 'flat'
  return v > 0 ? 'profit' : 'loss'
}

function shortMoney(v: number | null | undefined): string {
  if (v == null || !Number.isFinite(v)) return '—'
  return Math.abs(v) >= 100 && Math.abs(v - Math.round(v)) < 0.01 ? String(Math.round(v)) : v.toFixed(2)
}

function zoneMeta(entry: FundPoolView): { zone: 'safe' | 'daily' | 'rebound' | 'cap'; label: string } {
  const lv = entry.metrics.current_layers
  const p = entry.pool
  if (lv >= p.max_buy_layers - 0.001) return { zone: 'cap', label: '封顶区' }
  if (lv > p.daily_target_layers + 0.001) return { zone: 'rebound', label: '博反弹区' }
  if (lv > p.safe_min_layers + 0.001) return { zone: 'daily', label: '日常区' }
  return { zone: 'safe', label: '安全仓' }
}

function layerBlockZone(idx: number, entry: FundPoolView): 'safe' | 'daily' | 'rebound' | 'cap' {
  if (idx <= entry.pool.safe_min_layers) return 'safe'
  if (idx <= entry.pool.daily_target_layers) return 'daily'
  if (idx <= entry.pool.max_buy_layers) return 'rebound'
  return 'cap'
}

function layerBlockFill(idx: number, currentLayers: number): string {
  const fill = Math.max(0, Math.min(1, currentLayers - (idx - 1)))
  return `${(fill * 100).toFixed(0)}%`
}

function compactAction(entry: FundPoolView): { cls: string; title: string; sub: string } {
  const dec = entry.decision
  const m = entry.metrics
  if (dec.action === 'DATA_UNAVAILABLE') {
    return { cls: 'warn', title: '行情暂缺', sub: '点右上角刷新' }
  }
  if (isClosed.value) {
    const todayPnl = m.est_today_profit
    const pnlText =
      Math.abs(todayPnl) < 0.005
        ? '今日平盘 ¥0.00'
        : todayPnl > 0
          ? `今日赚 +¥${money(todayPnl)}`
          : `今日亏 -¥${money(Math.abs(todayPnl))}`
    const refHint =
      dec.action === 'TAKE_PROFIT_25'
        ? '已达25%线·明早留意清仓'
        : dec.action === 'BUY_DIP'
          ? `收盘参照：${dec.suggested_layers_text}`
          : dec.action === 'SELL_RALLY'
            ? `收盘参照：${dec.suggested_layers_text}`
            : '15:00 已截止下单'
    return { cls: pnlClass(todayPnl), title: pnlText, sub: refHint }
  }
  if (dec.action === 'TAKE_PROFIT_25') {
    return { cls: 'alert', title: `触及25% · 清到底仓 ¥${shortMoney(m.base_amount)}`, sub: `需卖 ¥${shortMoney(dec.suggested_max_amount)}` }
  }
  if (dec.action === 'BUY_DIP') {
    const amt =
      Math.abs(dec.suggested_min_amount - dec.suggested_max_amount) < 0.01
        ? `¥${shortMoney(dec.suggested_max_amount)}`
        : `¥${shortMoney(dec.suggested_min_amount)}~${shortMoney(dec.suggested_max_amount)}`
    return { cls: 'buy', title: `${dec.suggested_layers_text} · ${amt}`, sub: '15:00 前补仓' }
  }
  if (dec.action === 'SELL_RALLY') {
    return { cls: 'sell', title: `${dec.suggested_layers_text} · 约 ¥${shortMoney(dec.suggested_min_amount)}`, sub: '仅卖满7天' }
  }
  if (dec.action === 'HOLD_SAFE') {
    return { cls: 'safe', title: `≤${entry.pool.safe_min_layers}层安全仓 · 不动`, sub: '大涨不卖底仓' }
  }
  if (dec.action === 'HOLD_MAX_LAYERS') {
    return { cls: 'cap', title: `已达${entry.pool.max_buy_layers}层上限 · 不动`, sub: '继续跌不加仓' }
  }
  if (dec.action === 'HOLD_LOCKED') {
    return { cls: 'muted', title: '无满7天份额 · 睡觉', sub: '未满7天不做T' }
  }
  if (dec.action === 'WATCH_DIP') {
    return { cls: 'muted', title: '小跌 · 睡觉或补0.25层', sub: `约 ¥${shortMoney(dec.suggested_max_amount)}` }
  }
  return { cls: 'muted', title: '无信号 · 安心睡觉', sub: '< +2% 不操作' }
}

function poolShortName(name: string): string {
  return name.replace(/方向$/, '')
}

function selectCard(idx: number) {
  activeIndex.value = idx
  const track = deckRef.value
  if (!track) return
  const card = track.children[idx] as HTMLElement | undefined
  if (card) {
    card.scrollIntoView({ behavior: 'smooth', inline: 'center', block: 'nearest' })
  }
}

function onDeckScroll() {
  const track = deckRef.value
  if (!track || !track.children.length) return
  const center = track.scrollLeft + track.clientWidth / 2
  let best = 0
  let bestDist = Infinity
  for (let i = 0; i < track.children.length; i++) {
    const el = track.children[i] as HTMLElement
    const elCenter = el.offsetLeft + el.offsetWidth / 2
    const d = Math.abs(elCenter - center)
    if (d < bestDist) {
      bestDist = d
      best = i
    }
  }
  activeIndex.value = best
}

function toggleItem(itemId: number) {
  expandedItems.value = { ...expandedItems.value, [itemId]: !expandedItems.value[itemId] }
}

function shouldAutoRefresh(d: FundDashboardData): boolean {
  const allItems = d.pools.flatMap((p) => p.items.filter((i) => i.enabled))
  if (!allItems.length) return false
  if (allItems.some((i) => !i.quote.ok)) return true
  if (d.market_phase === 'TRADING') return true
  if (d.market_phase === 'CLOSED') {
    // If latest fetched quote is before today's 15:00 close, auto-refresh once so closing prices show immediately!
    const cutoff = `${d.trade_date}T15:00:00`
    return allItems.some((i) => !i.quote.fetched_at || i.quote.fetched_at.slice(0, 19) < cutoff)
  }
  return false
}

async function load(autoRefresh = false) {
  loading.value = true
  error.value = ''
  try {
    const d = await fundApi.dashboard()
    data.value = d
    if (activeIndex.value >= d.pools.length) activeIndex.value = 0
    if (autoRefresh && shouldAutoRefresh(d)) {
      void refreshQuotes(true)
    }
  } catch (e) {
    error.value = (e as Error).message
  } finally {
    loading.value = false
  }
}

async function refreshQuotes(silent = false) {
  if (refreshing.value) return
  refreshing.value = true
  error.value = ''
  if (!silent) note.value = ''
  try {
    data.value = await fundApi.refresh()
    if (!silent) note.value = isClosed.value ? '已更新收盘价' : '已更新实时价'
  } catch (e) {
    if (!silent) error.value = (e as Error).message
  } finally {
    refreshing.value = false
  }
}

async function sendNowReport() {
  if (sending.value) return
  sending.value = true
  error.value = ''
  note.value = ''
  try {
    const res = await fundApi.sendReport()
    await load(false)
    const st = res.delivery?.status
    note.value = st === 'SENT' ? '日报已推到微信' : `微信：${deliveryText(st)}`
  } catch (e) {
    error.value = (e as Error).message
  } finally {
    sending.value = false
  }
}

async function sendTestWechat() {
  if (sending.value) return
  sending.value = true
  error.value = ''
  note.value = ''
  try {
    const res = await fundApi.testNotification()
    await load(false)
    note.value = res.status === 'SENT' ? '测试消息已发送' : `未送达：${res.reason || deliveryText(res.status)}`
  } catch (e) {
    error.value = (e as Error).message
  } finally {
    sending.value = false
  }
}

async function openHistory() {
  historyOpen.value = true
  try {
    history.value = await fundApi.history(15)
  } catch (e) {
    error.value = (e as Error).message
  }
}

// Transaction modal
function openNewTx(pool: FundPoolView, item: FundItemView, direction: 'BUY' | 'SELL') {
  txPool.value = pool
  txItem.value = item
  txEditing.value = null
  Object.assign(txForm, {
    direction,
    trade_date: todayDate.value,
    before_cutoff: true,
    confirm_date: '',
    amount: direction === 'BUY' ? pool.pool.layer_amount : Math.min(pool.pool.layer_amount, item.eligible_sell_amount || pool.pool.layer_amount),
    min_hold_days: item.share_class === 'A' ? 30 : item.default_hold_days || 7,
    note: '',
    update_value: true,
  })
  txOpen.value = true
}

function openEditTx(pool: FundPoolView, item: FundItemView, tx: FundTx) {
  txPool.value = pool
  txItem.value = item
  txEditing.value = tx
  Object.assign(txForm, {
    direction: tx.direction,
    trade_date: tx.trade_date,
    before_cutoff: tx.before_cutoff,
    confirm_date: tx.confirm_date,
    amount: tx.amount,
    min_hold_days: tx.min_hold_days,
    note: tx.note,
    update_value: false,
  })
  txOpen.value = true
}

function quickBuyLayers(mult: number) {
  if (!txPool.value) return
  txForm.amount = Number((txPool.value.pool.layer_amount * mult).toFixed(2))
}

function quickSellFraction(frac: number, label: string) {
  if (!txItem.value) return
  const base = txItem.value.eligible_sell_amount || txItem.value.current_value
  txForm.amount = Number((base * frac).toFixed(2))
  if (!txForm.note) txForm.note = label
}

async function saveTx() {
  if (!txItem.value || busy.value) return
  busy.value = true
  error.value = ''
  try {
    if (txEditing.value) {
      await fundApi.patchTx(txEditing.value.id, {
        trade_date: txForm.trade_date,
        before_cutoff: txForm.before_cutoff,
        confirm_date: txForm.confirm_date || undefined,
        amount: txForm.amount,
        min_hold_days: txForm.min_hold_days,
        note: txForm.note,
        update_value: txForm.update_value,
      })
      note.value = '批次已更新'
    } else {
      await fundApi.addTx(txItem.value.id, {
        direction: txForm.direction,
        trade_date: txForm.trade_date,
        before_cutoff: txForm.before_cutoff,
        confirm_date: txForm.confirm_date || undefined,
        amount: txForm.amount,
        min_hold_days: txForm.min_hold_days,
        note: txForm.note,
        update_value: txForm.update_value,
      })
      note.value = txForm.direction === 'BUY' ? '已记买入' : '已记卖出'
    }
    txOpen.value = false
    await load(false)
  } catch (e) {
    error.value = (e as Error).message
  } finally {
    busy.value = false
  }
}

async function removeTx(tx: FundTx) {
  try {
    await showConfirmDialog({
      title: '删除记录',
      message: `删除 ${tx.trade_date} ${tx.direction === 'BUY' ? '买入' : '卖出'} ¥${money(tx.amount)}？`,
      confirmButtonText: '删除',
      cancelButtonText: '取消',
    })
  } catch {
    return
  }
  try {
    await fundApi.deleteTx(tx.id, false)
    note.value = '已删除'
    await load(false)
  } catch (e) {
    error.value = (e as Error).message
  }
}

// Sync modal
function openSync(item: FundItemView) {
  syncItemRef.value = item
  syncForm.current_value = item.current_value
  syncForm.cumulative_profit = item.cumulative_profit
  syncOpen.value = true
}

async function saveSync() {
  if (!syncItemRef.value || busy.value) return
  busy.value = true
  error.value = ''
  try {
    await fundApi.syncItem(syncItemRef.value.id, {
      current_value: syncForm.current_value,
      cumulative_profit: syncForm.cumulative_profit,
    })
    syncOpen.value = false
    note.value = '已校对支付宝持仓'
    await load(false)
  } catch (e) {
    error.value = (e as Error).message
  } finally {
    busy.value = false
  }
}

// Item modal
function openItemModal(poolId: number, item: FundItemView | null) {
  itemEditing.value = item
  Object.assign(itemForm, {
    pool_id: item?.pool_id ?? poolId,
    name: item?.name ?? '',
    fund_code: item?.fund_code ?? '',
    share_class: item?.share_class ?? 'C',
    proxy_etf_code: item?.proxy_etf_code ?? '',
    proxy_etf_name: item?.proxy_etf_name ?? '',
    default_hold_days: item?.default_hold_days ?? 7,
    current_value: item?.current_value ?? 0,
    cumulative_profit: item?.cumulative_profit ?? 0,
    notes: item?.notes ?? '',
    enabled: item?.enabled ?? true,
  })
  itemOpen.value = true
}

async function saveItem() {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try {
    const payload = { ...itemForm }
    if (itemEditing.value) {
      await fundApi.patchItem(itemEditing.value.id, payload)
      note.value = '映射已更新'
    } else {
      await fundApi.createItem(payload)
      note.value = '已添加基金'
    }
    itemOpen.value = false
    await load(false)
  } catch (e) {
    error.value = (e as Error).message
  } finally {
    busy.value = false
  }
}

async function removeItem(item: FundItemView) {
  try {
    await showConfirmDialog({
      title: '删除基金',
      message: `移除「${item.name}」？`,
      confirmButtonText: '删除',
      cancelButtonText: '取消',
    })
  } catch {
    return
  }
  try {
    await fundApi.deleteItem(item.id)
    itemOpen.value = false
    note.value = '已移除'
    await load(false)
  } catch (e) {
    error.value = (e as Error).message
  }
}

// Pool modal
function openPoolModal(p: FundPoolView | null) {
  poolEditing.value = p
  Object.assign(poolForm, {
    name: p?.pool.name ?? '',
    total_budget: p?.pool.total_budget ?? 2000,
    total_layers: p?.pool.total_layers ?? 10,
    max_buy_layers: p?.pool.max_buy_layers ?? 8,
    safe_min_layers: p?.pool.safe_min_layers ?? 2,
    safe_max_layers: p?.pool.safe_max_layers ?? 3,
    daily_target_layers: p?.pool.daily_target_layers ?? 5,
    profit_take_ratio: p?.pool.profit_take_ratio ?? 0.25,
    profit_warn_ratio: p?.pool.profit_warn_ratio ?? 0.225,
    base_layers: p?.pool.base_layers ?? 1,
    notes: p?.pool.notes ?? '',
    enabled: p?.pool.enabled ?? true,
  })
  poolOpen.value = true
}

async function savePool() {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try {
    if (poolEditing.value) {
      await fundApi.patchPool(poolEditing.value.pool.id, { ...poolForm })
      note.value = '预算已更新'
    } else {
      await fundApi.createPool({ ...poolForm })
      note.value = '已新增方向'
      await load(false)
      await nextTick()
      if (data.value) selectCard(data.value.pools.length - 1)
      poolOpen.value = false
      return
    }
    poolOpen.value = false
    await load(false)
  } catch (e) {
    error.value = (e as Error).message
  } finally {
    busy.value = false
  }
}

// Settings modal
function openSettings() {
  if (!data.value) return
  Object.assign(settingsForm, data.value.settings)
  disciplineOpen.value = false
  settingsOpen.value = true
}

async function saveSettings() {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try {
    await fundApi.updateSettings({
      notifications_enabled: settingsForm.notifications_enabled,
      report_time: settingsForm.report_time,
      daily_limit: settingsForm.daily_limit,
      discipline_notice: settingsForm.discipline_notice,
    })
    settingsOpen.value = false
    note.value = '设置已保存'
    await load(false)
  } catch (e) {
    error.value = (e as Error).message
  } finally {
    busy.value = false
  }
}

onMounted(() => {
  void load(true)
})
</script>

<template>
  <section class="fd-shell">
    <!-- 顶部极简总盈亏英雄条 + 右上角收起态「77纪律」 -->
    <div class="fd-hero" v-if="data" :class="pnlClass(data.summary.total_est_today_profit)">
      <div class="fd-heroTop">
        <div class="fd-phase" :class="phaseBadge.cls">
          <i class="fd-pulse"></i>{{ phaseBadge.text }}
        </div>
        <div class="fd-cornerTools">
          <button
            class="fd-iconPill"
            :disabled="refreshing"
            aria-label="刷新行情"
            @click="refreshQuotes(false)"
          >
            <van-icon aria-hidden="true" name="replay" :class="{ spin: refreshing }" />
          </button>
          <button class="fd-disciplineCorner" @click="disciplineOpen = true">
            <van-icon aria-hidden="true" name="bookmark-o" />77纪律
          </button>
        </div>
      </div>

      <div class="fd-heroMain">
        <div class="fd-todayBlock">
          <span class="fd-label">{{ isClosed ? '今日收盘盈亏' : '今日估算盈亏' }}</span>
          <strong class="fd-bigPnl" :class="pnlClass(data.summary.total_est_today_profit)">
            {{ signedMoney(data.summary.total_est_today_profit) }}
          </strong>
        </div>
        <div class="fd-metaGrid">
          <div>
            <span>总持仓</span>
            <b>¥{{ shortMoney(data.summary.total_value) }}<small>/{{ shortMoney(data.summary.total_budget) }}</small></b>
          </div>
          <div>
            <span>累计盈亏</span>
            <b :class="pnlClass(data.summary.total_est_cumulative_profit)">
              {{ signedMoney(data.summary.total_est_cumulative_profit) }}
            </b>
          </div>
          <div>
            <span>满7天可卖</span>
            <b>¥{{ shortMoney(data.summary.total_eligible_sell) }}</b>
          </div>
          <div>
            <span>更新</span>
            <b>{{ latestQuoteTime ? timeText(latestQuoteTime).slice(-5) : '—' }}</b>
          </div>
        </div>
      </div>
    </div>

    <div v-if="error" class="error strip" role="alert">
      {{ error }} <button class="linkBtn" @click="load(false)">重试</button>
    </div>
    <div v-if="note" class="fd-toast" role="status">
      {{ note }}
      <button class="iconBtn" aria-label="关闭" @click="note = ''"><van-icon aria-hidden="true" name="cross" /></button>
    </div>

    <p v-if="loading && !data" class="mutedText" role="status">读取中…</p>

    <template v-if="data">
      <!-- 方向快切胶囊条 -->
      <div class="fd-tabs">
        <button
          v-for="(entry, idx) in data.pools"
          :key="entry.pool.id"
          class="fd-tab"
          :class="{ active: idx === activeIndex }"
          @click="selectCard(idx)"
        >
          <span class="fd-tabName">{{ poolShortName(entry.pool.name) }}</span>
          <span
            v-if="entry.reference_quote"
            class="fd-tabPct"
            :class="pnlClass(entry.reference_quote.change_pct)"
          >
            {{ signedPct(entry.reference_quote.change_pct) }}
          </span>
          <span v-else class="fd-tabPct flat">—</span>
        </button>
        <button class="fd-tab fd-tabAdd" aria-label="新增方向" @click="openPoolModal(null)">
          <van-icon aria-hidden="true" name="plus" />
        </button>
      </div>

      <!-- 名片式左右滑动卡片区 -->
      <div ref="deckRef" class="fd-deck" @scroll.passive="onDeckScroll">
        <article v-for="entry in data.pools" :key="entry.pool.id" class="fd-card">
          <!-- 名片头：方向名 + 区域色标 + 今日红绿盈亏 -->
          <div class="fd-cardHead">
            <div>
              <div class="fd-cardTitleRow">
                <h2>{{ poolShortName(entry.pool.name) }}</h2>
                <span class="fd-zonePill" :class="zoneMeta(entry).zone">
                  {{ entry.metrics.current_layers.toFixed(1) }}层 · {{ zoneMeta(entry).label }}
                </span>
              </div>
              <span class="fd-cardSub">1层 ¥{{ shortMoney(entry.pool.layer_amount) }} · 满仓 ¥{{ shortMoney(entry.pool.total_budget) }}</span>
            </div>
            <div class="fd-cardPnl">
              <strong :class="pnlClass(entry.metrics.est_today_profit)">
                {{ signedMoney(entry.metrics.est_today_profit) }}
              </strong>
              <span
                v-if="entry.reference_quote"
                class="fd-cardPct"
                :class="pnlClass(entry.reference_quote.change_pct)"
              >
                {{ signedPct(entry.reference_quote.change_pct) }}
              </span>
              <span v-else class="fd-cardPct flat">待刷新</span>
            </div>
          </div>

          <!-- 今日核心结论条（1 行无废话） -->
          <div class="fd-actionStrip" :class="compactAction(entry).cls">
            <strong>{{ compactAction(entry).title }}</strong>
            <span>{{ compactAction(entry).sub }}</span>
          </div>

          <!-- 10 格四色分层卡尺（安全金 / 日常蓝 / 博反弹紫 / 封顶灰） -->
          <div class="fd-rulerBox">
            <div class="fd-rulerHead">
              <span>仓位分层 <b>{{ entry.metrics.current_layers.toFixed(2) }} / {{ entry.pool.total_layers }}</b></span>
              <button class="fd-tinyBtn" @click="openPoolModal(entry)">调参数</button>
            </div>
            <div class="fd-blocks" :style="{ gridTemplateColumns: `repeat(${entry.pool.total_layers}, minmax(0, 1fr))` }">
              <div
                v-for="idx in entry.pool.total_layers"
                :key="idx"
                class="fd-block"
                :class="[layerBlockZone(idx, entry), { filled: entry.metrics.current_layers >= idx - 0.45 }]"
                :title="`第 ${idx} 层`"
              >
                <span class="fd-blockFill" :style="{ width: layerBlockFill(idx, entry.metrics.current_layers) }"></span>
                <i>{{ idx }}</i>
              </div>
            </div>
            <div class="fd-legend">
              <span><i class="lg safe"></i>1-{{ entry.pool.safe_min_layers }} 安全</span>
              <span><i class="lg daily"></i>{{ entry.pool.safe_min_layers + 1 }}-{{ entry.pool.daily_target_layers }} 日常</span>
              <span><i class="lg rebound"></i>{{ entry.pool.daily_target_layers + 1 }}-{{ entry.pool.max_buy_layers }} 反弹</span>
              <span><i class="lg cap"></i>{{ entry.pool.max_buy_layers + 1 }}-{{ entry.pool.total_layers }} 封顶</span>
            </div>
          </div>

          <!-- 3 项核心指标 -->
          <div class="fd-kpiRow">
            <div>
              <span>持有</span>
              <b>¥{{ shortMoney(entry.metrics.current_value) }}</b>
            </div>
            <div>
              <span>满7天可卖</span>
              <b class="fd-freeVal">¥{{ shortMoney(entry.metrics.eligible_sell_amount) }}</b>
              <small v-if="entry.metrics.locked_amount > 0.01">锁 ¥{{ shortMoney(entry.metrics.locked_amount) }}</small>
            </div>
            <div>
              <span>累计 / 25%线</span>
              <b :class="pnlClass(entry.metrics.est_cumulative_profit)">
                {{ signedMoney(entry.metrics.est_cumulative_profit) }}
              </b>
              <small>目标 ¥{{ shortMoney(entry.metrics.profit_target) }}</small>
            </div>
          </div>

          <!-- 特别提示（仅在触发预警/30天A类/超5层时出现） -->
          <div v-if="entry.extra_notes.length" class="fd-alerts">
            <p v-for="tip in entry.extra_notes" :key="tip">{{ tip }}</p>
          </div>

          <!-- 池内 ETF 行情 + 点开记账 -->
          <div class="fd-etfList">
            <div v-for="item in entry.items" :key="item.id" class="fd-etfItem">
              <button type="button" class="fd-etfRow" @click="toggleItem(item.id)">
                <div class="fd-etfLeft">
                  <strong>{{ item.name }}</strong>
                  <span>
                    {{ item.proxy_etf_code.split('.')[0] }}
                    <template v-if="item.fund_code">· {{ item.fund_code }}</template>
                    · {{ item.share_class }}类
                  </span>
                </div>
                <div class="fd-etfMid">
                  <template v-if="item.quote.ok">
                    <b>{{ item.quote.price?.toFixed(3) }}</b>
                    <em :class="pnlClass(item.quote.change_pct)">{{ signedPct(item.quote.change_pct) }}</em>
                  </template>
                  <em v-else class="flat">待刷新</em>
                </div>
                <div class="fd-etfRight">
                  <b>¥{{ shortMoney(item.current_value) }}</b>
                  <em :class="pnlClass(item.est_today_profit)">{{ signedMoney(item.est_today_profit) }}</em>
                </div>
                <van-icon aria-hidden="true" :name="expandedItems[item.id] ? 'arrow-up' : 'arrow-down'" class="fd-chev" />
              </button>

              <div v-if="expandedItems[item.id]" class="fd-etfDrawer">
                <div class="fd-drawerBtns">
                  <button class="fd-act buy" @click="openNewTx(entry, item, 'BUY')">+ 买</button>
                  <button class="fd-act sell" @click="openNewTx(entry, item, 'SELL')">- 卖</button>
                  <button class="fd-act" @click="openSync(item)">校对</button>
                  <button class="fd-act" @click="openItemModal(entry.pool.id, item)">改映射</button>
                </div>

                <div class="fd-miniLots">
                  <div v-if="item.next_unlock" class="fd-unlockTip">
                    最近解冻：{{ item.next_unlock.eligible_sell_date }}（剩 {{ item.next_unlock.days_remaining }} 天 · ¥{{ shortMoney(item.next_unlock.amount) }}）
                  </div>
                  <div v-for="tx in item.transactions" :key="tx.id" class="fd-lotLine">
                    <span class="fd-lotDir" :class="tx.direction === 'BUY' ? 'buy' : 'sell'">
                      {{ tx.direction === 'BUY' ? '买' : '卖' }}
                    </span>
                    <b>¥{{ shortMoney(tx.amount) }}</b>
                    <span class="fd-lotDate">{{ tx.trade_date.slice(5) }}→{{ tx.confirm_date.slice(5) }}</span>
                    <span
                      v-if="tx.direction === 'BUY' && tx.remaining_amount > 0.005 && tx.eligibility"
                      class="fd-lotStat"
                      :class="tx.eligibility.eligible ? 'ready' : 'wait'"
                    >
                      {{ tx.eligibility.eligible ? `满${tx.min_hold_days}天` : `剩${tx.eligibility.days_remaining}天` }}
                    </span>
                    <span v-else-if="tx.direction === 'BUY'" class="fd-lotStat done">已卖</span>
                    <span class="fd-lotOps">
                      <button type="button" @click="openEditTx(entry, item, tx)">改</button>
                      <button type="button" class="del" @click="removeTx(tx)">删</button>
                    </span>
                  </div>
                </div>
              </div>
            </div>
          </div>

          <div class="fd-cardFoot">
            <button class="fd-tinyBtn" @click="openItemModal(entry.pool.id, null)">+ 加基金</button>
            <span class="fd-footHint">点基金行可记买卖 / 改日期</span>
          </div>
        </article>
      </div>

      <!-- 底部滑动指示点 -->
      <div class="fd-dots" aria-label="切换方向名片">
        <button
          v-for="(entry, idx) in data.pools"
          :key="entry.pool.id"
          :class="{ active: idx === activeIndex }"
          :aria-label="entry.pool.name"
          @click="selectCard(idx)"
        ></button>
      </div>

      <!-- 极简底部 1 行状态条 -->
      <footer class="fd-footerBar">
        <span class="fd-wxStat">
          <i class="dot" :class="{ good: data.status.sendkey_configured && data.settings.notifications_enabled }"></i>
          {{ data.settings.report_time }} 微信 · {{ data.status.quota.used }}/{{ data.status.quota.limit }}
        </span>
        <div class="fd-footerBtns">
          <button :disabled="sending" @click="sendNowReport">{{ sending ? '发送中' : '发日报' }}</button>
          <button @click="openHistory">历史</button>
          <button @click="openSettings">设置</button>
        </div>
      </footer>
    </template>

    <!-- 抽屉：收起在一角的「77 纪律」彩色速查卡 -->
    <van-popup
      :show="disciplineOpen"
      position="bottom"
      round
      safe-area-inset-bottom
      :style="{ maxHeight: '88dvh' }"
      @click-overlay="disciplineOpen = false"
    >
      <div class="sheet fd-ruleSheet">
        <div class="sectionTitle">
          <h2>📌 77 交易纪律</h2>
          <button type="button" class="iconBtn" aria-label="关闭" @click="disciplineOpen = false">
            <van-icon aria-hidden="true" name="cross" />
          </button>
        </div>

        <div class="fd-ruleCards">
          <div class="fd-rCard dip">
            <strong>大跌补仓 · 8层封顶</strong>
            <div class="fd-rGrid">
              <span>&lt; 3%</span><b>睡 / +0.25层</b>
              <span>3%~4%</span><b>+0.5~1层</b>
              <span>4%~6%</span><b>+1层</b>
              <span>6%~8%</span><b>+1.5~2层</b>
              <span>≥ 8%</span><b>+2层（8层停）</b>
            </div>
          </div>

          <div class="fd-rCard rally">
            <strong>大涨止盈 · 仅卖满7天</strong>
            <div class="fd-rGrid">
              <span>&lt; +2%</span><b>不卖，睡觉</b>
              <span>+2%~4%</span><b>手动 -1层</b>
              <span>+4%~5%</span><b>支付宝 -1/4</b>
              <span>+5%~8%</span><b>支付宝 -1/3</b>
              <span>≥ +8%</span><b>支付宝 -1/2</b>
            </div>
          </div>

          <div class="fd-rCard safe">
            <strong>安全底仓 &amp; 25% 保收益</strong>
            <p><b>≤ 2 层</b>无论涨多少一律不减仓。</p>
            <p>累计赚满预算 <b>25%</b> 一键清到 <b>1 层底仓</b>（机器人 1000→留400；恒科/软件 500→留200）。</p>
          </div>

          <div class="fd-rCard rebound">
            <strong>仓位节奏</strong>
            <p>安全仓 <b>2~3 层</b> ｜ 日常 <b>5 层</b> ｜ 大跌加到 <b>8 层</b>博完反弹立刻回收到 <b>5 层</b>。</p>
          </div>
        </div>

        <div class="fd-ruleFoot">
          <button class="linkBtn" @click="showFullNotice = !showFullNotice">
            {{ showFullNotice ? '收起完整文字' : '查看完整备忘' }}
          </button>
          <button class="secondary compactBtn" @click="openSettings">编辑公告 / 提醒时间</button>
        </div>
        <pre v-if="showFullNotice && data" class="disciplineText">{{ data.settings.discipline_notice }}</pre>
      </div>
    </van-popup>

    <!-- 抽屉：历史日报 -->
    <van-popup
      :show="historyOpen"
      position="bottom"
      round
      safe-area-inset-bottom
      :style="{ maxHeight: '85dvh' }"
      @click-overlay="historyOpen = false"
    >
      <div class="sheet">
        <div class="sectionTitle">
          <h2>日报与微信回执</h2>
          <button type="button" class="iconBtn" aria-label="关闭" @click="historyOpen = false">
            <van-icon aria-hidden="true" name="cross" />
          </button>
        </div>
        <div class="fd-histBar">
          <button class="secondary compactBtn" :disabled="sending" @click="sendTestWechat">测个人微信</button>
          <button class="primary compactBtn" :disabled="sending" @click="sendNowReport">立刻发日报</button>
        </div>
        <p v-if="!history?.reports.length" class="meta">暂无记录</p>
        <details v-for="r in history?.reports || []" :key="r.id" class="reportItem">
          <summary>
            <strong>{{ r.title }}</strong>
            <span class="meta">{{ timeText(r.evaluated_at) }}</span>
          </summary>
          <pre class="reportBody">{{ r.body }}</pre>
        </details>
      </div>
    </van-popup>

    <!-- 弹窗：记买卖 / 改批次 -->
    <van-popup
      :show="txOpen"
      position="bottom"
      round
      safe-area-inset-bottom
      :style="{ maxHeight: '92dvh' }"
      @click-overlay="!busy && (txOpen = false)"
    >
      <form class="sheet" @submit.prevent="saveTx">
        <div class="sectionTitle">
          <h2>{{ txEditing ? '修改批次' : txForm.direction === 'BUY' ? '记买入' : '记卖出' }}</h2>
          <button type="button" class="iconBtn" aria-label="关闭" @click="txOpen = false">
            <van-icon aria-hidden="true" name="cross" />
          </button>
        </div>
        <p v-if="txItem" class="meta">
          {{ txItem.name }} · 持有 ¥{{ money(txItem.current_value) }} · 满期可卖 ¥{{ money(txItem.eligible_sell_amount) }}
        </p>

        <div v-if="!txEditing" class="quickChips">
          <template v-if="txForm.direction === 'BUY' && txPool">
            <button type="button" class="chipBtn" @click="quickBuyLayers(0.25)">0.25层</button>
            <button type="button" class="chipBtn" @click="quickBuyLayers(0.5)">0.5层</button>
            <button type="button" class="chipBtn" @click="quickBuyLayers(1)">1层(¥{{ shortMoney(txPool.pool.layer_amount) }})</button>
            <button type="button" class="chipBtn" @click="quickBuyLayers(1.5)">1.5层</button>
            <button type="button" class="chipBtn" @click="quickBuyLayers(2)">2层</button>
          </template>
          <template v-else-if="txForm.direction === 'SELL' && txPool && txItem">
            <button
              type="button"
              class="chipBtn"
              @click="txForm.amount = Math.min(txPool.pool.layer_amount, txItem.eligible_sell_amount || txItem.current_value)"
            >
              -1层
            </button>
            <button type="button" class="chipBtn" @click="quickSellFraction(0.25, '减1/4')">满期1/4</button>
            <button type="button" class="chipBtn" @click="quickSellFraction(1 / 3, '减1/3')">满期1/3</button>
            <button type="button" class="chipBtn" @click="quickSellFraction(0.5, '减1/2')">满期1/2</button>
            <button type="button" class="chipBtn" @click="quickSellFraction(1, '全卖满期')">全卖满期</button>
          </template>
        </div>

        <label>金额（元）<input v-model.number="txForm.amount" type="number" step="0.01" min="0.01" required /></label>
        <div class="formRow">
          <label>下单日<input v-model="txForm.trade_date" type="date" required /></label>
          <label>免赎回费天数
            <select v-model.number="txForm.min_hold_days">
              <option :value="7">7天（C类）</option>
              <option :value="30">30天（A类）</option>
              <option :value="0">0天（ETF）</option>
            </select>
          </label>
        </div>
        <div class="line">
          <span>15:00 前下单（T+1确认）</span>
          <van-switch v-model="txForm.before_cutoff" size="22px" />
        </div>
        <label>确认日 <small>留空自动算</small><input v-model="txForm.confirm_date" type="date" /></label>
        <label>备注 <small>选填</small><input v-model="txForm.note" maxlength="200" /></label>
        <div class="line">
          <span>自动同步更新当前持有金额</span>
          <van-switch v-model="txForm.update_value" size="22px" />
        </div>
        <button class="primary wide" :disabled="busy">{{ busy ? '保存中…' : '保存' }}</button>
      </form>
    </van-popup>

    <!-- 弹窗：校对支付宝 -->
    <van-popup
      :show="syncOpen"
      position="bottom"
      round
      safe-area-inset-bottom
      :style="{ maxHeight: '85dvh' }"
      @click-overlay="!busy && (syncOpen = false)"
    >
      <form class="sheet" @submit.prevent="saveSync">
        <div class="sectionTitle">
          <h2>校对支付宝</h2>
          <button type="button" class="iconBtn" aria-label="关闭" @click="syncOpen = false">
            <van-icon aria-hidden="true" name="cross" />
          </button>
        </div>
        <p v-if="syncItemRef" class="meta">{{ syncItemRef.name }}（不影响已有满 7 天批次）</p>
        <label>当前持有金额（元）<input v-model.number="syncForm.current_value" type="number" step="0.01" min="0" required /></label>
        <label>累计收益（元，亏损填负数）<input v-model.number="syncForm.cumulative_profit" type="number" step="0.01" required /></label>
        <button class="primary wide" :disabled="busy">{{ busy ? '保存中…' : '保存' }}</button>
      </form>
    </van-popup>

    <!-- 弹窗：编辑基金映射 -->
    <van-popup
      :show="itemOpen"
      position="bottom"
      round
      safe-area-inset-bottom
      :style="{ maxHeight: '92dvh' }"
      @click-overlay="!busy && (itemOpen = false)"
    >
      <form class="sheet" @submit.prevent="saveItem">
        <div class="sectionTitle">
          <h2>{{ itemEditing ? '改基金映射' : '添加基金' }}</h2>
          <button type="button" class="iconBtn" aria-label="关闭" @click="itemOpen = false">
            <van-icon aria-hidden="true" name="cross" />
          </button>
        </div>
        <label>基金名称<input v-model="itemForm.name" required maxlength="100" /></label>
        <div class="formRow">
          <label>场外代码 <small>选填</small><input v-model.trim="itemForm.fund_code" maxlength="20" placeholder="018344" /></label>
          <label>类别
            <select v-model="itemForm.share_class">
              <option value="C">C类</option>
              <option value="A">A类</option>
              <option value="ETF">ETF</option>
              <option value="OTHER">其他</option>
            </select>
          </label>
        </div>
        <div class="formRow">
          <label>盯盘 ETF 代码<input v-model.trim="itemForm.proxy_etf_code" required placeholder="562500.SH" /></label>
          <label>ETF 简称 <small>选填</small><input v-model="itemForm.proxy_etf_name" maxlength="80" /></label>
        </div>
        <div class="formRow">
          <label>默认满期天数<input v-model.number="itemForm.default_hold_days" type="number" min="0" max="365" required /></label>
          <label>所属方向
            <select v-model.number="itemForm.pool_id" required>
              <option v-for="p in data?.pools || []" :key="p.pool.id" :value="p.pool.id">{{ p.pool.name }}</option>
            </select>
          </label>
        </div>
        <button class="primary wide" :disabled="busy">{{ busy ? '保存中…' : '保存' }}</button>
        <button v-if="itemEditing" type="button" class="quietBtn wide" @click="removeItem(itemEditing)">删除基金</button>
      </form>
    </van-popup>

    <!-- 弹窗：调方向参数 -->
    <van-popup
      :show="poolOpen"
      position="bottom"
      round
      safe-area-inset-bottom
      :style="{ maxHeight: '92dvh' }"
      @click-overlay="!busy && (poolOpen = false)"
    >
      <form class="sheet" @submit.prevent="savePool">
        <div class="sectionTitle">
          <h2>{{ poolEditing ? '调整方向参数' : '新增方向' }}</h2>
          <button type="button" class="iconBtn" aria-label="关闭" @click="poolOpen = false">
            <van-icon aria-hidden="true" name="cross" />
          </button>
        </div>
        <label>方向名<input v-model="poolForm.name" required maxlength="60" /></label>
        <div class="formRow">
          <label>满仓预算（元）<input v-model.number="poolForm.total_budget" type="number" step="100" min="100" required /></label>
          <label>总层数<input v-model.number="poolForm.total_layers" type="number" min="1" max="100" required /></label>
        </div>
        <div class="formRow">
          <label>加仓上限（层）<input v-model.number="poolForm.max_buy_layers" type="number" step="0.5" min="1" max="100" required /></label>
          <label>安全仓下限（层）<input v-model.number="poolForm.safe_min_layers" type="number" step="0.5" min="0" max="100" required /></label>
        </div>
        <div class="formRow">
          <label>日常仓（层）<input v-model.number="poolForm.daily_target_layers" type="number" step="0.5" min="0" max="100" required /></label>
          <label>保收益比例<input v-model.number="poolForm.profit_take_ratio" type="number" step="0.01" min="0.05" max="5" required /></label>
        </div>
        <button class="primary wide" :disabled="busy">{{ busy ? '保存中…' : '保存' }}</button>
      </form>
    </van-popup>

    <!-- 弹窗：提醒与纪律正文设置 -->
    <van-popup
      :show="settingsOpen"
      position="bottom"
      round
      safe-area-inset-bottom
      :style="{ maxHeight: '92dvh' }"
      @click-overlay="!busy && (settingsOpen = false)"
    >
      <form class="sheet" @submit.prevent="saveSettings">
        <div class="sectionTitle">
          <h2>提醒与纪律设置</h2>
          <button type="button" class="iconBtn" aria-label="关闭" @click="settingsOpen = false">
            <van-icon aria-hidden="true" name="cross" />
          </button>
        </div>
        <div class="line">
          <span>开启 14:35 微信提醒</span>
          <van-switch v-model="settingsForm.notifications_enabled" size="22px" />
        </div>
        <div class="formRow">
          <label>提醒时间<input v-model="settingsForm.report_time" type="time" min="09:30" max="14:58" required /></label>
          <label>每日上限<input v-model.number="settingsForm.daily_limit" type="number" min="1" max="100" required /></label>
        </div>
        <label>纪律备忘全文<textarea v-model="settingsForm.discipline_notice" rows="8" required></textarea></label>
        <button class="primary wide" :disabled="busy">{{ busy ? '保存中…' : '保存' }}</button>
      </form>
    </van-popup>
  </section>
</template>
