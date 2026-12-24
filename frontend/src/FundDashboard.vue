<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { Icon as VanIcon, Popup as VanPopup, Switch as VanSwitch, showConfirmDialog } from 'vant'
import { timeText } from './api'
import { deliveryText } from './display'
import {
  fundApi,
  money,
  providerLabel,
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

const showFullNotice = ref(false)
const showHistory = ref(false)
const expandedLots = ref<Record<number, boolean>>({})

// Modals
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

function decisionClass(severity: string) {
  if (severity === 'ALERT') return 'alert'
  if (severity === 'BUY') return 'buy'
  if (severity === 'SELL') return 'sell'
  if (severity === 'ERROR') return 'issue'
  if (severity === 'MUTED') return 'muted'
  return 'ok'
}

function pctClass(v: number | null | undefined) {
  if (v == null) return ''
  if (v > 0) return 'up'
  if (v < 0) return 'down'
  return ''
}

function layerBarWidth(layers: number, total: number) {
  const pct = (layers / Math.max(1, total)) * 100
  return Math.max(0, Math.min(100, pct)).toFixed(1) + '%'
}

function profitBarWidth(progress: number) {
  return Math.max(0, Math.min(100, progress)).toFixed(1) + '%'
}

async function load() {
  loading.value = true
  error.value = ''
  try {
    data.value = await fundApi.dashboard()
  } catch (e) {
    error.value = (e as Error).message
  } finally {
    loading.value = false
  }
}

async function loadHistory() {
  try {
    history.value = await fundApi.history(20)
  } catch (e) {
    error.value = (e as Error).message
  }
}

async function refreshQuotes() {
  if (refreshing.value) return
  refreshing.value = true
  error.value = ''
  note.value = ''
  try {
    data.value = await fundApi.refresh()
    note.value = '已刷新全部监控 ETF 实时行情并重算 77 纪律'
  } catch (e) {
    error.value = (e as Error).message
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
    await load()
    if (showHistory.value) await loadHistory()
    const st = res.delivery?.status
    note.value =
      st === 'SENT'
        ? '今日基金日报已推送至你的微信'
        : `日报已生成（微信状态：${deliveryText(st)}${res.delivery?.reason ? ' · ' + res.delivery.reason : ''}）`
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
    await load()
    if (showHistory.value) await loadHistory()
    note.value =
      res.status === 'SENT'
        ? '测试微信已发送到你的个人通道（不影响爸爸的股票提醒）'
        : `测试未送达：${deliveryText(res.status)}${res.reason ? ' · ' + res.reason : ''}`
  } catch (e) {
    error.value = (e as Error).message
  } finally {
    sending.value = false
  }
}

function toggleLots(itemId: number) {
  expandedLots.value = { ...expandedLots.value, [itemId]: !expandedLots.value[itemId] }
}

function openNewTx(pool: FundPoolView, item: FundItemView, direction: 'BUY' | 'SELL' = 'BUY') {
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

function quickBuyLayers(multiplier: number) {
  if (!txPool.value) return
  txForm.amount = Number((txPool.value.pool.layer_amount * multiplier).toFixed(2))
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
      note.value = '交易批次已更新，已重算满 7 天份额'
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
      note.value = txForm.direction === 'BUY' ? '已记录买入并更新仓位与确认日' : '已记录卖出并按先进先出扣减满期份额'
    }
    txOpen.value = false
    await load()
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
      message: `确认删除 ${tx.trade_date} ${tx.direction === 'BUY' ? '买入' : '卖出'} ${money(tx.amount)} 元？`,
      confirmButtonText: '删除',
      cancelButtonText: '取消',
    })
  } catch {
    return
  }
  try {
    await fundApi.deleteTx(tx.id, false)
    note.value = '交易记录已删除（如需同步总市值可点击“校对支付宝”）'
    await load()
  } catch (e) {
    error.value = (e as Error).message
  }
}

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
    note.value = `已同步「${syncItemRef.value.name}」支付宝持有金额与累计收益`
    await load()
  } catch (e) {
    error.value = (e as Error).message
  } finally {
    busy.value = false
  }
}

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
      note.value = '基金与 ETF 映射已更新'
    } else {
      await fundApi.createItem(payload)
      note.value = '已新增基金监控映射'
    }
    itemOpen.value = false
    await load()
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
      message: `确认移除「${item.name}（${item.proxy_etf_code}）」及其记账记录？`,
      confirmButtonText: '删除',
      cancelButtonText: '取消',
    })
  } catch {
    return
  }
  try {
    await fundApi.deleteItem(item.id)
    itemOpen.value = false
    note.value = '基金已删除'
    await load()
  } catch (e) {
    error.value = (e as Error).message
  }
}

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
      note.value = '方向池参数已更新'
    } else {
      await fundApi.createPool({ ...poolForm })
      note.value = '已新增方向池'
    }
    poolOpen.value = false
    await load()
  } catch (e) {
    error.value = (e as Error).message
  } finally {
    busy.value = false
  }
}

function openSettings() {
  if (!data.value) return
  Object.assign(settingsForm, data.value.settings)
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
    note.value = '基金公告与提醒设置已保存'
    await load()
  } catch (e) {
    error.value = (e as Error).message
  } finally {
    busy.value = false
  }
}

async function toggleHistoryPanel() {
  showHistory.value = !showHistory.value
  if (showHistory.value && !history.value) {
    await loadHistory()
  }
}

onMounted(() => {
  void load()
})
</script>

<template>
  <section class="fundPage">
    <div v-if="!isolated" class="fundTopBar">
      <a href="#/" class="back"><van-icon aria-hidden="true" name="arrow-left" />返回股票雷达</a>
      <span class="meta">独立页面 · 建议手机收藏 #/fund 直达</span>
    </div>

    <div class="pageHead fundHead">
      <div>
        <h1>我的基金 · 77 纪律</h1>
        <p v-if="data">
          {{ data.trade_date }}（{{ data.is_trading_day ? '交易日' : '休市日' }}）· 每日
          {{ data.settings.report_time }} 独立微信推送
        </p>
      </div>
      <div class="fundHeadActions">
        <button class="primary" :disabled="refreshing || loading" @click="refreshQuotes">
          <van-icon aria-hidden="true" name="replay" :class="{ spin: refreshing }" />{{
            refreshing ? '刷新行情中' : '刷新 ETF 行情'
          }}
        </button>
        <button class="secondary" :disabled="sending || loading" @click="sendNowReport">
          <van-icon aria-hidden="true" name="chat-o" />{{ sending ? '推送中…' : '推送日报' }}
        </button>
      </div>
    </div>

    <div v-if="error" class="error strip" role="alert">
      {{ error }} <button class="linkBtn" @click="load">重新加载</button>
    </div>
    <div v-if="note" class="notice strip" role="status">
      {{ note }}
      <button class="iconBtn" aria-label="关闭提示" @click="note = ''">
        <van-icon aria-hidden="true" name="cross" />
      </button>
    </div>

    <p v-if="loading && !data" class="mutedText" role="status">正在读取基金仓位与 77 纪律…</p>

    <template v-if="data">
      <!-- 全局总览 -->
      <div class="summary fundSummary">
        <div>
          <span><i class="dot blue"></i>当前持仓 / 总预算</span>
          <strong>¥{{ money(data.summary.total_value) }}</strong>
          <small class="meta">总预算 ¥{{ money(data.summary.total_budget) }}</small>
        </div>
        <div>
          <span><i class="dot good"></i>满期可免手续费卖</span>
          <strong>¥{{ money(data.summary.total_eligible_sell) }}</strong>
          <small class="meta">锁定期 ¥{{ money(data.summary.total_locked) }}</small>
        </div>
        <div>
          <span><i class="dot amber"></i>预估累计收益</span>
          <strong :class="pctClass(data.summary.total_est_cumulative_profit)">
            {{ signedMoney(data.summary.total_est_cumulative_profit) }}
          </strong>
          <small class="meta">今日估算 {{ signedMoney(data.summary.total_est_today_profit) }}</small>
        </div>
        <div>
          <span><i class="dot"></i>今日操作信号</span>
          <strong>{{ data.summary.action_count }} 个</strong>
          <small class="meta">
            {{ data.status.sendkey_configured ? `微信额度 ${data.status.quota.used}/${data.status.quota.limit}` : '待配个人 SendKey' }}
          </small>
        </div>
      </div>

      <!-- 置顶 77 纪律公告栏 -->
      <section class="panel fundBoard">
        <div class="sectionTitle">
          <div>
            <h2>📌 77 交易纪律公告栏</h2>
            <p class="meta">大跌不恐慌，大涨不贪心 · 稳稳把收益落入自己口袋</p>
          </div>
          <div class="fundInlineBtns">
            <button class="linkBtn" @click="showFullNotice = !showFullNotice">
              {{ showFullNotice ? '收起全文' : '展开完整纪律' }}
            </button>
            <button class="secondary compactBtn" @click="openSettings">
              <van-icon aria-hidden="true" name="setting-o" />编辑公告/推送
            </button>
          </div>
        </div>

        <div class="ruleGrid">
          <div class="ruleCard">
            <strong>📉 大跌补仓（上限 8 层）</strong>
            <ul>
              <li>&lt; 3%：睡觉或补 0.25 层</li>
              <li>3% ~ 3.99%：加 0.5 ~ 1 层</li>
              <li>4% ~ 5.99%：加 1 层</li>
              <li>6% ~ 7.99%：加 1.5 ~ 2 层</li>
              <li>≥ 8%：直接加 2 层；达 8 层不动</li>
            </ul>
          </div>
          <div class="ruleCard">
            <strong>📈 大涨止盈（仅卖满 7 天）</strong>
            <ul>
              <li>&lt; +2.0%：微涨不提醒，睡觉</li>
              <li>+2.0% ~ +3.99%：手动减 1 层</li>
              <li>+4.0% ~ +4.99%：减 1/4（支付宝选）</li>
              <li>+5.0% ~ +7.99%：减 1/3 ｜ ≥ 8% 减 1/2</li>
              <li>硬规则：≤ 2 层安全仓一律不减仓</li>
            </ul>
          </div>
          <div class="ruleCard">
            <strong>🎯 25% 保收益 &amp; 仓位节奏</strong>
            <ul>
              <li>机器人（4000）：收益达 1000 清到底仓 400</li>
              <li>恒科/软件（各 2000）：收益达 500 清到底仓 200</li>
              <li>安全仓 2~3 层 ｜ 日常保持 5 层玩</li>
              <li>大跌加到 8 层博完反弹立刻回收子弹回 5 层</li>
            </ul>
          </div>
        </div>

        <pre v-if="showFullNotice" class="disciplineText">{{ data.settings.discipline_notice }}</pre>
      </section>

      <!-- 三大方向池列表 -->
      <div class="sectionTitle fundSectionBar">
        <h2>方向监控池（{{ data.pools.length }} 个方向）</h2>
        <button class="secondary compactBtn" @click="openPoolModal(null)">
          <van-icon aria-hidden="true" name="plus" />新增方向池
        </button>
      </div>

      <section v-for="entry in data.pools" :key="entry.pool.id" class="panel poolCard">
        <div class="poolHeader">
          <div>
            <div class="poolTitleRow">
              <h3>{{ entry.pool.name }}</h3>
              <span class="tag" :class="decisionClass(entry.decision.severity)">
                {{ entry.decision.suggested_layers_text }}
              </span>
            </div>
            <p class="meta">
              满仓 ¥{{ money(entry.pool.total_budget) }}（{{ entry.pool.total_layers }} 层，1 层 = ¥{{
                money(entry.pool.layer_amount)
              }}）· 安全仓 {{ entry.pool.safe_min_layers }}~{{ entry.pool.safe_max_layers }} 层 · 25% 保收益线 ¥{{
                money(entry.metrics.profit_target)
              }}
            </p>
          </div>
          <button class="secondary compactBtn" @click="openPoolModal(entry)">
            <van-icon aria-hidden="true" name="edit" />调预算
          </button>
        </div>

        <!-- 判定横幅 -->
        <div class="decisionBanner" :class="decisionClass(entry.decision.severity)">
          <strong>{{ entry.decision.headline }}</strong>
          <p>{{ entry.decision.detail }}</p>
          <p v-for="tip in entry.extra_notes" :key="tip" class="extraTip">💡 {{ tip }}</p>
        </div>

        <!-- 仓位层数与保收益进度 -->
        <div class="meterRow">
          <div class="meterBox">
            <div class="meterHead">
              <span>当前仓位 <b>{{ entry.metrics.current_layers.toFixed(2) }} / {{ entry.pool.total_layers }} 层</b></span>
              <span class="meta">¥{{ money(entry.metrics.current_value) }} / ¥{{ money(entry.pool.total_budget) }}</span>
            </div>
            <div class="progressTrack">
              <div class="progressFill" :style="{ width: layerBarWidth(entry.metrics.current_layers, entry.pool.total_layers) }"></div>
              <span class="marker" style="left: 20%" title="2层安全仓"></span>
              <span class="marker" style="left: 50%" title="5层日常仓"></span>
              <span class="marker max" style="left: 80%" title="8层加仓上限"></span>
            </div>
            <div class="meterFoot">
              <span>满期可卖 <b>¥{{ money(entry.metrics.eligible_sell_amount) }}</b></span>
              <span>锁定期 ¥{{ money(entry.metrics.locked_amount) }}</span>
            </div>
          </div>

          <div class="meterBox">
            <div class="meterHead">
              <span>25% 保收益进度</span>
              <b :class="pctClass(entry.metrics.est_cumulative_profit)">
                {{ signedMoney(entry.metrics.est_cumulative_profit) }} / ¥{{ money(entry.metrics.profit_target) }}
              </b>
            </div>
            <div class="progressTrack">
              <div
                class="progressFill profit"
                :class="{ warn: entry.metrics.near_profit_warning || entry.decision.action === 'TAKE_PROFIT_25' }"
                :style="{ width: profitBarWidth(entry.metrics.profit_progress_pct) }"
              ></div>
            </div>
            <div class="meterFoot">
              <span>已同步收益 {{ signedMoney(entry.metrics.cumulative_profit) }}</span>
              <span>今日盘中估算 {{ signedMoney(entry.metrics.est_today_profit) }}</span>
            </div>
          </div>
        </div>

        <!-- 池内基金 / ETF 映射卡片 -->
        <div class="itemList">
          <article v-for="item in entry.items" :key="item.id" class="fundItemCard">
            <div class="fundItemTop">
              <div>
                <div class="fundItemName">
                  <strong>{{ item.name }}</strong>
                  <span class="pill">{{ item.share_class }} 类</span>
                  <span v-if="item.fund_code" class="pill code">场外 {{ item.fund_code }}</span>
                </div>
                <div class="etfRow">
                  <span>盯盘 ETF：<b>{{ item.proxy_etf_code }}</b> {{ item.proxy_etf_name }}</span>
                  <template v-if="item.quote.ok">
                    <span class="quotePrice">现价 {{ item.quote.price?.toFixed(3) }}</span>
                    <strong class="quotePct" :class="pctClass(item.quote.change_pct)">
                      {{ signedPct(item.quote.change_pct) }}
                    </strong>
                    <small class="meta">{{ providerLabel(item.quote.provider) }}</small>
                  </template>
                  <span v-else class="warnBadge">{{ item.quote.error || '点击上方刷新 ETF 行情' }}</span>
                </div>
              </div>
              <div class="fundItemMoney">
                <div>持有 <b>¥{{ money(item.current_value) }}</b></div>
                <small class="meta">
                  满期可卖 ¥{{ money(item.eligible_sell_amount) }} · 锁仓 ¥{{ money(item.locked_amount) }}
                </small>
                <small v-if="item.next_unlock" class="meta">
                  最近解冻：{{ item.next_unlock.eligible_sell_date }}（还剩 {{ item.next_unlock.days_remaining }} 天，¥{{
                    money(item.next_unlock.amount)
                  }}）
                </small>
              </div>
            </div>

            <p v-if="item.notes" class="itemNote">{{ item.notes }}</p>

            <div class="itemActions">
              <button class="primary compactBtn" @click="openNewTx(entry, item, 'BUY')">+ 记买入</button>
              <button class="secondary compactBtn" @click="openNewTx(entry, item, 'SELL')">- 记卖出</button>
              <button class="secondary compactBtn" @click="openSync(item)">校对支付宝</button>
              <button class="secondary compactBtn" @click="openItemModal(entry.pool.id, item)">改映射</button>
              <button class="linkBtn" @click="toggleLots(item.id)">
                {{ expandedLots[item.id] ? '收起批次' : `满7天批次 (${item.transactions.length})` }}
              </button>
            </div>

            <div v-if="expandedLots[item.id]" class="lotList">
              <p v-if="!item.transactions.length" class="meta">暂无记账记录，点击「+ 记买入」即可自动追踪满 7 天。</p>
              <div v-for="tx in item.transactions" :key="tx.id" class="lotRow">
                <div>
                  <span class="tag" :class="tx.direction === 'BUY' ? 'buy' : 'sell'">
                    {{ tx.direction === 'BUY' ? '买入' : '卖出' }}
                  </span>
                  <b>¥{{ money(tx.amount) }}</b>
                  <span class="meta">
                    下单 {{ tx.trade_date }}（{{ tx.before_cutoff ? '15点前' : '15点后' }}）→ 确认 {{ tx.confirm_date }}
                  </span>
                  <div class="meta">
                    <template v-if="tx.direction === 'BUY' && tx.remaining_amount > 0.005 && tx.eligibility">
                      剩 ¥{{ money(tx.remaining_amount) }} ·
                      <b :class="tx.eligibility.eligible ? 'up' : 'warnInline'">
                        {{
                          tx.eligibility.eligible
                            ? `✅ 已满 ${tx.min_hold_days} 天（免手续费）`
                            : `⏳ 还剩 ${tx.eligibility.days_remaining} 天（${tx.eligibility.eligible_sell_date} 满 ${tx.min_hold_days} 天）`
                        }}
                      </b>
                    </template>
                    <template v-else-if="tx.direction === 'BUY'">已全部按先进先出卖出</template>
                    <template v-if="tx.note"> · {{ tx.note }}</template>
                  </div>
                </div>
                <div class="lotBtns">
                  <button class="linkBtn" @click="openEditTx(entry, item, tx)">改日期</button>
                  <button class="linkBtn dangerLink" @click="removeTx(tx)">删</button>
                </div>
              </div>
            </div>
          </article>
        </div>

        <div class="poolFoot">
          <span class="meta">{{ entry.pool.notes }}</span>
          <button class="linkBtn" @click="openItemModal(entry.pool.id, null)">
            <van-icon aria-hidden="true" name="plus" />在此方向添加基金/ETF
          </button>
        </div>
      </section>

      <!-- 独立微信推送状态与日报历史 -->
      <section class="panel side fundChannelBox">
        <div class="sectionTitle">
          <div>
            <h2>独立微信通道（仅推给自己）</h2>
            <p class="meta">
              使用独立环境变量 FUND_SERVERCHAN_SENDKEY，与爸爸的股票推送完全隔离
            </p>
          </div>
          <div class="fundInlineBtns">
            <button class="secondary compactBtn" :disabled="sending" @click="sendTestWechat">发送测试微信</button>
            <button class="linkBtn" @click="toggleHistoryPanel">
              {{ showHistory ? '收起历史' : '查看日报与回执' }}
            </button>
          </div>
        </div>
        <div class="line">
          <span>个人 SendKey</span>
          <b>{{ data.status.sendkey_configured ? '已配置' : '未配置（请写进后端 .env）' }}</b>
        </div>
        <div class="line">
          <span>自动提醒时间</span>
          <b>{{ data.status.scheduler_enabled ? `交易日 ${data.settings.report_time}` : '调度未启用' }}</b>
        </div>
        <div class="line">
          <span>下次自动触发</span>
          <b>{{ timeText(data.status.next_report_at) }}</b>
        </div>
        <div class="line">
          <span>最近推送回执</span>
          <b>
            {{ data.latest_delivery ? `${deliveryText(data.latest_delivery.status)} · ${timeText(data.latest_delivery.created_at)}` : '尚无推送' }}
          </b>
        </div>
        <p v-if="data.latest_delivery?.reason" class="meta">{{ data.latest_delivery.reason }}</p>

        <div v-if="showHistory && history" class="fundHistory">
          <h3>最近日报记录</h3>
          <p v-if="!history.reports.length" class="meta">暂无日报记录</p>
          <details v-for="r in history.reports" :key="r.id" class="reportItem">
            <summary>
              <strong>{{ r.title }}</strong>
              <span class="meta">{{ timeText(r.evaluated_at) }}</span>
            </summary>
            <pre class="reportBody">{{ r.body }}</pre>
          </details>
        </div>
      </section>
    </template>

    <!-- 弹窗 1：记买入 / 卖出 / 编辑批次 -->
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
          <h2>
            {{ txEditing ? '修改交易批次' : txForm.direction === 'BUY' ? '记录买入 / 加仓' : '记录卖出 / 减仓' }}
          </h2>
          <button type="button" class="iconBtn" aria-label="关闭" @click="txOpen = false">
            <van-icon aria-hidden="true" name="cross" />
          </button>
        </div>
        <p v-if="txItem" class="meta">
          {{ txItem.name }}（盯 {{ txItem.proxy_etf_code }}）· 当前持有 ¥{{ money(txItem.current_value) }} · 满期可卖 ¥{{
            money(txItem.eligible_sell_amount)
          }}
        </p>

        <div v-if="!txEditing" class="quickChips">
          <template v-if="txForm.direction === 'BUY' && txPool">
            <button type="button" class="chipBtn" @click="quickBuyLayers(0.25)">0.25 层</button>
            <button type="button" class="chipBtn" @click="quickBuyLayers(0.5)">0.5 层</button>
            <button type="button" class="chipBtn" @click="quickBuyLayers(1)">1 层 (¥{{ txPool.pool.layer_amount }})</button>
            <button type="button" class="chipBtn" @click="quickBuyLayers(1.5)">1.5 层</button>
            <button type="button" class="chipBtn" @click="quickBuyLayers(2)">2 层</button>
          </template>
          <template v-else-if="txForm.direction === 'SELL' && txPool && txItem">
            <button type="button" class="chipBtn" @click="txForm.amount = Math.min(txPool.pool.layer_amount, txItem.eligible_sell_amount || txItem.current_value)">
              减 1 层
            </button>
            <button type="button" class="chipBtn" @click="quickSellFraction(0.25, '大涨 4% 减 1/4')">满期 1/4</button>
            <button type="button" class="chipBtn" @click="quickSellFraction(1 / 3, '大涨 5% 减 1/3')">满期 1/3</button>
            <button type="button" class="chipBtn" @click="quickSellFraction(0.5, '大涨 8% 减 1/2')">满期 1/2</button>
            <button type="button" class="chipBtn" @click="quickSellFraction(1, '全部卖出')">全卖满期</button>
          </template>
        </div>

        <label>
          交易金额（元）
          <input v-model.number="txForm.amount" type="number" step="0.01" min="0.01" required />
        </label>
        <div class="formRow">
          <label>
            下单日期
            <input v-model="txForm.trade_date" type="date" required />
          </label>
          <label>
            免高额赎回费天数
            <select v-model.number="txForm.min_hold_days">
              <option :value="7">7 天（常规 C 类）</option>
              <option :value="30">30 天（A 类免赎回费）</option>
              <option :value="0">0 天（场内 ETF）</option>
            </select>
          </label>
        </div>
        <div class="line">
          <span>15:00 前下单（T+1 交易日确认）</span>
          <van-switch v-model="txForm.before_cutoff" size="22px" />
        </div>
        <label>
          手动指定确认日期 <small>留空自动按交易日历推算</small>
          <input v-model="txForm.confirm_date" type="date" />
        </label>
        <label>
          备注 <small>选填</small>
          <input v-model="txForm.note" maxlength="200" placeholder="例如：大跌 4% 补 1 层" />
        </label>
        <div class="line">
          <span>同步自动增减该基金“当前持有金额”</span>
          <van-switch v-model="txForm.update_value" size="22px" />
        </div>
        <button class="primary wide" :disabled="busy">{{ busy ? '保存中…' : '保存交易记录' }}</button>
      </form>
    </van-popup>

    <!-- 弹窗 2：一键校对支付宝当前市值与累计收益 -->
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
          <h2>校对支付宝最新持仓</h2>
          <button type="button" class="iconBtn" aria-label="关闭" @click="syncOpen = false">
            <van-icon aria-hidden="true" name="cross" />
          </button>
        </div>
        <p v-if="syncItemRef" class="meta">
          {{ syncItemRef.name }} · 核对支付宝里显示的持有金额和累计收益，不会影响已有满 7 天批次记录。
        </p>
        <label>
          当前持有金额（元）
          <input v-model.number="syncForm.current_value" type="number" step="0.01" min="0" required />
        </label>
        <label>
          累计收益（元，可填负数）
          <input v-model.number="syncForm.cumulative_profit" type="number" step="0.01" required />
        </label>
        <button class="primary wide" :disabled="busy">{{ busy ? '保存中…' : '保存核对结果' }}</button>
      </form>
    </van-popup>

    <!-- 弹窗 3：编辑/新增 场外基金 ↔ 场内 ETF 映射 -->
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
          <h2>{{ itemEditing ? '编辑基金与 ETF 映射' : '添加基金与 ETF 映射' }}</h2>
          <button type="button" class="iconBtn" aria-label="关闭" @click="itemOpen = false">
            <van-icon aria-hidden="true" name="cross" />
          </button>
        </div>
        <label>
          基金名称
          <input v-model="itemForm.name" required maxlength="100" placeholder="例如：易方达国证机器人联接C" />
        </label>
        <div class="formRow">
          <label>
            支付宝场外代码 <small>选填</small>
            <input v-model.trim="itemForm.fund_code" maxlength="20" placeholder="如 018344" />
          </label>
          <label>
            份额类型
            <select v-model="itemForm.share_class">
              <option value="C">C 类（通常满 7 天免）</option>
              <option value="A">A 类（常需满 30 天）</option>
              <option value="ETF">场内 ETF</option>
              <option value="OTHER">其他</option>
            </select>
          </label>
        </div>
        <div class="formRow">
          <label>
            跟踪的场内 ETF 代码 <small>必填</small>
            <input v-model.trim="itemForm.proxy_etf_code" required placeholder="如 562500.SH / 159530.SZ" />
          </label>
          <label>
            场内 ETF 名称 <small>选填</small>
            <input v-model="itemForm.proxy_etf_name" maxlength="80" placeholder="如 机器人ETF华夏" />
          </label>
        </div>
        <div class="formRow">
          <label>
            默认免手续费天数
            <input v-model.number="itemForm.default_hold_days" type="number" min="0" max="365" required />
          </label>
          <label>
            所属方向池
            <select v-model.number="itemForm.pool_id" required>
              <option v-for="p in data?.pools || []" :key="p.pool.id" :value="p.pool.id">{{ p.pool.name }}</option>
            </select>
          </label>
        </div>
        <label>
          备注 <small>选填</small>
          <textarea v-model="itemForm.notes" rows="2" maxlength="300"></textarea>
        </label>
        <div v-if="itemEditing" class="line">
          <span>启用监控</span>
          <van-switch v-model="itemForm.enabled" size="22px" />
        </div>
        <button class="primary wide" :disabled="busy">{{ busy ? '保存中…' : '保存基金映射' }}</button>
        <button v-if="itemEditing" type="button" class="quietBtn wide" @click="removeItem(itemEditing)">
          删除这只基金
        </button>
      </form>
    </van-popup>

    <!-- 弹窗 4：编辑/新增 方向池预算与参数 -->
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
          <h2>{{ poolEditing ? '调整方向池预算与参数' : '新增方向池' }}</h2>
          <button type="button" class="iconBtn" aria-label="关闭" @click="poolOpen = false">
            <van-icon aria-hidden="true" name="cross" />
          </button>
        </div>
        <label>
          方向名称
          <input v-model="poolForm.name" required maxlength="60" placeholder="例如：机器人方向" />
        </label>
        <div class="formRow">
          <label>
            总预算 / 满仓金额（元）
            <input v-model.number="poolForm.total_budget" type="number" step="100" min="100" required />
          </label>
          <label>
            总分层数
            <input v-model.number="poolForm.total_layers" type="number" min="1" max="100" required />
          </label>
        </div>
        <div class="formRow">
          <label>
            加仓上限（层）
            <input v-model.number="poolForm.max_buy_layers" type="number" step="0.5" min="1" max="100" required />
          </label>
          <label>
            安全仓保护下限（层）
            <input v-model.number="poolForm.safe_min_layers" type="number" step="0.5" min="0" max="100" required />
          </label>
        </div>
        <div class="formRow">
          <label>
            日常目标仓位（层）
            <input v-model.number="poolForm.daily_target_layers" type="number" step="0.5" min="0" max="100" required />
          </label>
          <label>
            保收益清到底仓（层）
            <input v-model.number="poolForm.base_layers" type="number" step="0.5" min="0" max="100" required />
          </label>
        </div>
        <div class="formRow">
          <label>
            保收益触发比例（0.25 = 25%）
            <input v-model.number="poolForm.profit_take_ratio" type="number" step="0.01" min="0.05" max="5" required />
          </label>
          <label>
            接近预警比例（0.225 = 22.5%）
            <input v-model.number="poolForm.profit_warn_ratio" type="number" step="0.01" min="0.01" max="5" required />
          </label>
        </div>
        <label>
          备注 <small>选填</small>
          <textarea v-model="poolForm.notes" rows="2" maxlength="300"></textarea>
        </label>
        <button class="primary wide" :disabled="busy">{{ busy ? '保存中…' : '保存方向设置' }}</button>
      </form>
    </van-popup>

    <!-- 弹窗 5：编辑纪律公告与独立推送时间 -->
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
          <h2>纪律公告与微信提醒设置</h2>
          <button type="button" class="iconBtn" aria-label="关闭" @click="settingsOpen = false">
            <van-icon aria-hidden="true" name="cross" />
          </button>
        </div>
        <div class="line">
          <span>开启个人基金微信日报</span>
          <van-switch v-model="settingsForm.notifications_enabled" size="22px" />
        </div>
        <div class="formRow">
          <label>
            每日提醒时间（上海）
            <input v-model="settingsForm.report_time" type="time" min="09:30" max="14:58" required />
          </label>
          <label>
            每日推送上限
            <input v-model.number="settingsForm.daily_limit" type="number" min="1" max="100" required />
          </label>
        </div>
        <label>
          77 交易纪律公告正文（可随时自由修改）
          <textarea v-model="settingsForm.discipline_notice" rows="10" required></textarea>
        </label>
        <button class="primary wide" :disabled="busy">{{ busy ? '保存中…' : '保存公告与设置' }}</button>
      </form>
    </van-popup>
  </section>
</template>
