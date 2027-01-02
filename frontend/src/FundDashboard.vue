<script setup lang="ts">
import { computed, nextTick, onMounted, reactive, ref } from 'vue'
import { Icon as VanIcon, Popup as VanPopup, Switch as VanSwitch, showConfirmDialog } from 'vant'
import { timeText } from './api'
import { deliveryText } from './display'
import {
  checkingVersion,
  checkVersion,
  currentBuild,
  currentNotes,
  dismissReleaseNotice,
  reopenReleaseNotice,
  showReleaseNotice,
  versionMessage,
} from './version'
import {
  fundApi,
  money,
  signedMoney,
  signedPct,
  type AssetType,
  type BuyTier,
  type FundDashboardData,
  type FundHistoryData,
  type FundItemView,
  type FundPoolView,
  type FundSettings,
  type FundSipPlan,
  type FundTx,
  type LookupAssetItem,
  type MarketSession,
  type PoolRules,
  type SellTier,
  type SipFrequency,
} from './fundApi'

defineProps<{ isolated?: boolean }>()
const emit = defineEmits<{ accountDeleted: [] }>()

const loading = ref(false)
const refreshing = ref(false)
const sending = ref(false)
const busy = ref(false)
const error = ref('')
const modalError = ref('')
const note = ref('')
const data = ref<FundDashboardData | null>(null)
const history = ref<FundHistoryData | null>(null)
const presets = ref<Record<string, PoolRules>>({})

type DisciplinePresetKey = '77' | 'deep_swing_25' | '77_let_run' | 'grid' | 'conservative'
const DISCIPLINE_PRESET_OPTIONS: {
  key: DisciplinePresetKey
  title: string
  badge: string
  desc: string
  warn?: string
}[] = [
  {
    key: '77',
    title: '77 标准纪律',
    badge: '稳健通用',
    desc: '跌≥3%分批补，涨≥2%起卖，回撤最浅，适配宽基与均衡组合。',
  },
  {
    key: 'deep_swing_25',
    title: '深跌波段 25%',
    badge: '高波实测最高',
    desc: '跌≥4%才补，日常大涨不小卖，赚满 25% 一键清到底仓 1 层。',
    warn: '仅适机器人/软件/半导体等高波周期科技，避开长期阴跌赛道。',
  },
  {
    key: '77_let_run',
    title: '77 放飞版',
    badge: '只卖≥4%',
    desc: '跌≥3%补，去掉 2% 小涨档，折中兼顾大涨落袋与拿住利润。',
    warn: '宽基/黄金等低波标的极少涨超 4%，容易长期持仓不动。',
  },
  {
    key: 'grid',
    title: '均分网格',
    badge: '震荡横盘',
    desc: '±1.5%~5% 对称分档低吸高抛，适合箱体来回拉锯。',
  },
  {
    key: 'conservative',
    title: '保守早止盈',
    badge: '严控回撤',
    desc: '涨≥1.5% 即分批落袋，跌幅更深才补仓，偏防御型。',
  },
]
const selectedGlobalPreset = ref<DisciplinePresetKey>('77')
const dataBriefOpen = ref(false)

const activePresetSummary = computed(() => {
  const list = data.value?.pools || []
  if (!list.length) return '暂未建方向'
  const keys = Array.from(new Set(list.map((p) => p.pool.rules?.preset || '77')))
  if (keys.length === 1) {
    const hit = DISCIPLINE_PRESET_OPTIONS.find((o) => o.key === keys[0])
    return hit ? `全部：${hit.title}` : '全部：自定义规则'
  }
  return '各方向独立混配'
})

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
const deleteTxOpen = ref(false)
const deleteTxTarget = ref<FundTx | null>(null)
const deleteTxAdjust = ref(true)
const txForm = reactive({
  direction: 'BUY' as 'BUY' | 'SELL',
  trade_date: '',
  before_cutoff: true,
  confirm_date: '',
  amount: 0 as string | number,
  min_hold_days: 7,
  note: '',
  update_value: true,
})

const syncOpen = ref(false)
const syncItemRef = ref<FundItemView | null>(null)
const syncForm = reactive({
  current_value: '0',
  cumulative_profit: '0',
  today_profit: '',
  aligned_to_today: true,
})

const calibrateOpen = ref(false)
const calibrateAlignedToday = ref(true)
const calibrateRows = ref<
  {
    item_id: number
    pool_name: string
    name: string
    code: string
    settled_date: string | null
    current_value: string
    cumulative_profit: string
    today_profit: string
  }[]
>([])

const itemOpen = ref(false)
const itemEditing = ref<FundItemView | null>(null)
const lookupQuery = ref('')
const lookupBusy = ref(false)
const lookupHits = ref<LookupAssetItem[]>([])
const lookupMsg = ref('')
const itemForm = reactive({
  pool_id: 0,
  name: '',
  asset_type: 'OFF_FUND' as AssetType,
  market: 'CN' as MarketSession,
  confirm_days: 1,
  position_ratio: null as number | null,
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
const showRuleEditor = ref(false)
const poolForm = reactive({
  name: '',
  total_budget: 2000 as string | number,
  total_layers: 10 as string | number,
  max_buy_layers: 8 as string | number,
  safe_min_layers: 2 as string | number,
  safe_max_layers: 3 as string | number,
  daily_target_layers: 5 as string | number,
  profit_take_ratio: 0.25 as string | number,
  profit_warn_ratio: 0.225 as string | number,
  base_layers: 1 as string | number,
  notes: '',
  enabled: true,
})
const ruleDraft = reactive<PoolRules>({
  preset: '77',
  only_sell_eligible: true,
  safe_guard_enabled: true,
  profit_take_enabled: true,
  mild_dip_layers: 0.25,
  buy_tiers: [],
  sell_tiers: [],
})

const settingsOpen = ref(false)
const showWechatGuide = ref(false)
const showPwdChange = ref(false)
const sendkeyInput = ref('')
const pwdForm = reactive({ old_password: '', new_password: '' })
const settingsForm = reactive<FundSettings>({
  notifications_enabled: true,
  report_time: '14:35',
  daily_limit: 5,
  discipline_notice: '',
  nickname: '',
})

const sipListOpen = ref(false)
const sipFormOpen = ref(false)
const sipEditing = ref<FundSipPlan | null>(null)
const sipForm = reactive({
  fund_item_id: 0,
  amount: '100',
  frequency: 'WEEKLY' as SipFrequency,
  weekday: 1,
  day_of_month: '15' as string | number,
  start_date: '',
  note: '',
  enabled: true,
})

const todayDate = computed(() => data.value?.trade_date || new Date().toISOString().slice(0, 10))
const nextTradingDate = computed(() => data.value?.next_trading_date || todayDate.value)
const allSipPlans = computed(() => data.value?.sip_plans || [])
const activeSipCount = computed(() => allSipPlans.value.filter((s) => s.enabled).length)
const allFundOptions = computed(() => {
  const out: {
    id: number
    name: string
    poolName: string
    layerAmount: number
    settledToday: boolean
    market: MarketSession
    marketHoliday: string | null
    nextTradingDate: string
  }[] = []
  for (const p of data.value?.pools || []) {
    for (const it of p.items) {
      if (!it.enabled) continue
      out.push({
        id: it.id,
        name: it.name,
        poolName: poolShortName(p.pool.name),
        layerAmount: p.pool.layer_amount,
        settledToday: Boolean(it.settled_today),
        market: it.market || 'CN',
        marketHoliday: it.market_holiday || null,
        nextTradingDate: it.next_sip_trading_date || nextTradingDate.value,
      })
    }
  }
  return out
})
const selectedSipOption = computed(() => allFundOptions.value.find((o) => o.id === sipForm.fund_item_id) ?? null)
const selectedSipNextDate = computed(() => selectedSipOption.value?.nextTradingDate || nextTradingDate.value)
const phase = computed(() => data.value?.market_phase || (data.value?.is_trading_day ? 'TRADING' : 'HOLIDAY'))
const hkPhase = computed(() => data.value?.hk_market_phase || phase.value)
const isClosed = computed(() => phase.value === 'CLOSED' || phase.value === 'HOLIDAY')
const hasHkPool = computed(() =>
  (data.value?.pools || []).some((p) => p.pool_market === 'HK' || p.pool_market === 'MIXED'),
)
const hasTodayOfficialNav = computed(() =>
  (data.value?.pools || []).some((p) =>
    p.items.some((i) => i.enabled && i.quote.quote_kind === 'OFFICIAL_NAV' && i.quote.quote_date === todayDate.value),
  ),
)
const activePool = computed(() => data.value?.pools[activeIndex.value] ?? data.value?.pools[0] ?? null)

const phaseBadge = computed(() => {
  if (phase.value === 'TRADING') return { cls: 'live', text: `盘中 · ${data.value?.settings.report_time || '14:35'} 提醒` }
  if (phase.value === 'CLOSED' && hkPhase.value === 'TRADING' && hasHkPool.value) {
    return { cls: 'hk', text: 'A股已收 · 港股16:00收' }
  }
  if (phase.value === 'CLOSED' && hasTodayOfficialNav.value) return { cls: 'official', text: '已收盘 · 正式净值' }
  if (phase.value === 'CLOSED') return { cls: 'closed', text: '已收盘 · 晚间同步净值' }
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

function cloneRules(src?: PoolRules | null): PoolRules {
  if (!src) {
    return {
      preset: '77',
      only_sell_eligible: true,
      safe_guard_enabled: true,
      profit_take_enabled: true,
      mild_dip_layers: 0.25,
      buy_tiers: [
        { drop_gte: 8, add_min: 2, add_max: 2 },
        { drop_gte: 6, add_min: 1.5, add_max: 2 },
        { drop_gte: 4, add_min: 1, add_max: 1 },
        { drop_gte: 3, add_min: 0.5, add_max: 1 },
      ],
      sell_tiers: [
        { rise_gte: 8, mode: 'FRACTION', value: 0.5, label: '减仓 1/2' },
        { rise_gte: 5, mode: 'FRACTION', value: 0.3333, label: '减仓 1/3' },
        { rise_gte: 4, mode: 'FRACTION', value: 0.25, label: '减仓 1/4' },
        { rise_gte: 2, mode: 'LAYER', value: 1, label: '手动减仓 1 层' },
      ],
    }
  }
  return {
    preset: src.preset,
    only_sell_eligible: src.only_sell_eligible,
    safe_guard_enabled: src.safe_guard_enabled,
    profit_take_enabled: src.profit_take_enabled,
    mild_dip_layers: src.mild_dip_layers,
    buy_tiers: src.buy_tiers.map((t) => ({ ...t })),
    sell_tiers: src.sell_tiers.map((t) => ({ ...t })),
  }
}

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

function poolIsHkLiveAfterCn(entry: FundPoolView): boolean {
  return (entry.pool_market === 'HK' || entry.pool_market === 'MIXED') && phase.value === 'CLOSED' && hkPhase.value === 'TRADING'
}

function poolIsClosed(entry: FundPoolView): boolean {
  const p = entry.pool_phase || phase.value
  return p === 'CLOSED' || p === 'HOLIDAY'
}

function formatItemPrice(item: FundItemView): string {
  const p = item.quote.price
  if (p == null) return '—'
  if (item.quote.quote_kind === 'OFFICIAL_NAV' || item.quote.quote_kind === 'HOLDINGS_EST') return p.toFixed(4)
  if (item.asset_type === 'A_STOCK' || item.asset_type === 'HK_STOCK') return p.toFixed(2)
  return p.toFixed(3)
}

function itemTag(item: FundItemView): { cls: string; text: string } | null {
  if (item.market_holiday && item.market !== 'CN') {
    const shortHol = item.market_holiday.replace(/休市（(.+)）/, '·$1').replace(/休市/, '')
    return { cls: 'stock', text: `${shortHol}休市` }
  }
  if (item.quote.ok && item.quote.quote_kind === 'OFFICIAL_NAV') return { cls: 'official', text: '正式净值' }
  if (item.quote.ok && item.quote.quote_kind === 'HOLDINGS_EST') {
    const pctMatch = item.quote.detail?.match(/(\d+)%/)
    return { cls: 'est', text: pctMatch ? `穿透${pctMatch[1]}%` : '穿透估值' }
  }
  if (item.asset_type === 'HK_STOCK') return { cls: 'hk', text: '港股' }
  if (item.asset_type === 'A_STOCK') return { cls: 'stock', text: 'A股' }
  if (item.asset_type === 'ETF') return { cls: 'etf', text: '场内ETF' }
  if (item.market === 'US') return { cls: 'hk', text: '美T+2' }
  if (item.market === 'HK') return { cls: 'hk', text: '港T+2' }
  return null
}

function itemSubCode(item: FundItemView): string {
  if (item.asset_type === 'OFF_FUND') {
    const code = item.fund_code || item.proxy_etf_code.split('.')[0]
    const tTag = item.confirm_days === 2 ? 'T+2' : 'T+1'
    return `${code} · ${item.share_class}类 · ${tTag}`
  }
  const ticker = (item.proxy_etf_code || item.quote_key).replace(/\.(SH|SZ|BJ|HK)$/, '')
  return ticker
}

function itemSipBadge(item: FundItemView): string | null {
  const active = (item.sip_plans || []).filter((s) => s.enabled)
  if (!active.length) return null
  if (active.length > 1) return `定投 ${active.length}项`
  const sp = active[0]
  const shortFreq =
    sp.frequency === 'DAILY'
      ? '日'
      : sp.frequency === 'MONTHLY'
        ? `${sp.day_of_month}号`
        : sp.schedule_label.replace(/^每/, '')
  return `定投¥${shortMoney(sp.amount)}/${shortFreq}`
}

function compactAction(entry: FundPoolView): { cls: string; title: string; sub: string } {
  const dec = entry.decision
  const m = entry.metrics
  if (dec.action === 'DATA_UNAVAILABLE') {
    return { cls: 'warn', title: entry.items.length ? '行情暂缺' : '尚未添加标的', sub: entry.items.length ? '点右上角刷新' : '点下方 + 加标的' }
  }
  if (poolIsHkLiveAfterCn(entry)) {
    const todayPnl = m.est_today_profit
    const pnlText = Math.abs(todayPnl) < 0.005 ? '港股交易中 · ¥0.00' : `港股交易中 · ${signedMoney(todayPnl)}`
    return { cls: 'hk', title: pnlText, sub: '16:10按港股收盘结算' }
  }
  if (poolIsClosed(entry)) {
    const todayPnl = m.est_today_profit
    const pnlText =
      Math.abs(todayPnl) < 0.005
        ? '今日平盘 ¥0.00'
        : todayPnl > 0
          ? `今日赚 +¥${money(todayPnl)}`
          : `今日亏 -¥${money(Math.abs(todayPnl))}`
    const hasOfficial = entry.items.some(
      (i) => i.enabled && i.quote.quote_kind === 'OFFICIAL_NAV' && i.quote.quote_date === todayDate.value,
    )
    const refHint =
      dec.action === 'TAKE_PROFIT_25'
        ? '已达保收益线·明早留意'
        : entry.pool_phase === 'HOLIDAY' && entry.items.some((i) => i.market_holiday && i.market !== 'CN')
          ? entry.items.find((i) => i.market_holiday && i.market !== 'CN')!.market_holiday!
          : hasOfficial
            ? '已按正式净值结算'
            : dec.action === 'BUY_DIP' || dec.action === 'SELL_RALLY'
              ? `收盘参照：${dec.suggested_layers_text}`
              : entry.pool_market === 'HK'
                ? '港股16:00已收盘'
                : entry.pool_market === 'US'
                  ? '美股QDII按净值结算'
                  : '15:00 已截止下单'
    return { cls: pnlClass(todayPnl), title: pnlText, sub: refHint }
  }
  if (dec.action === 'TAKE_PROFIT_25') {
    return { cls: 'alert', title: `触及保收益线 · 留底仓 ¥${shortMoney(m.base_amount)}`, sub: `需卖 ¥${shortMoney(dec.suggested_max_amount)}` }
  }
  if (dec.action === 'BUY_DIP') {
    const amt =
      Math.abs(dec.suggested_min_amount - dec.suggested_max_amount) < 0.01
        ? `¥${shortMoney(dec.suggested_max_amount)}`
        : `¥${shortMoney(dec.suggested_min_amount)}~${shortMoney(dec.suggested_max_amount)}`
    return { cls: 'buy', title: `${dec.suggested_layers_text} · ${amt}`, sub: '15:00 前补仓' }
  }
  if (dec.action === 'SELL_RALLY') {
    return { cls: 'sell', title: `${dec.suggested_layers_text} · 约 ¥${shortMoney(dec.suggested_min_amount)}`, sub: entry.pool.rules.only_sell_eligible ? '仅卖满7天' : '按规则减仓' }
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
    return {
      cls: 'muted',
      title: entry.pool.rules.mild_dip_layers > 0 ? `小跌 · 睡或补${entry.pool.rules.mild_dip_layers}层` : '小跌 · 观望睡觉',
      sub: entry.pool.rules.mild_dip_layers > 0 ? `约 ¥${shortMoney(dec.suggested_max_amount)}` : '未达补仓线',
    }
  }
  return { cls: 'muted', title: '无信号 · 安心睡觉', sub: '未达止盈线' }
}

function splitNoteLine(text: string): { head: string; tail: string } {
  const idx = text.indexOf('：')
  if (idx > 0 && idx <= 16) {
    return { head: text.slice(0, idx), tail: text.slice(idx + 1) }
  }
  return { head: '', tail: text }
}

function poolShortName(name: string): string {
  return name.replace(/方向$/, '')
}

function formatBuyTier(t: BuyTier): string {
  return t.add_min === t.add_max ? `+${t.add_min}层` : `+${t.add_min}~${t.add_max}层`
}

function formatSellTier(t: SellTier): string {
  if (t.label) return t.label
  return t.mode === 'LAYER' ? `-${t.value}层` : `-${Math.round(t.value * 100)}%`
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
  if (d.market_phase === 'TRADING' || d.hk_market_phase === 'TRADING') return true
  if (d.market_phase === 'CLOSED') {
    const cnCutoff = `${d.trade_date}T15:00:00`
    const hkCutoff = `${d.trade_date}T16:00:00`
    const nowTime = d.as_of.slice(11, 16)
    return allItems.some((i) => {
      const f = i.quote.fetched_at ? i.quote.fetched_at.slice(0, 19) : ''
      if (!f) return true
      if (i.market === 'HK' && d.hk_market_phase === 'CLOSED' && f < hkCutoff) return true
      if (i.market !== 'HK' && f < cnCutoff) return true
      if (nowTime >= '21:00' && i.asset_type === 'OFF_FUND' && i.fund_code && i.quote.quote_kind !== 'OFFICIAL_NAV') {
        return true
      }
      return false
    })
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
    note.value = st === 'SENT' ? '日报已推到微信' : `微信：${res.delivery?.reason || deliveryText(st)}`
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
    note.value = res.status === 'SENT' ? '测试微信已送达' : `未送达：${res.reason || deliveryText(res.status)}`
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
  modalError.value = ''
  txPool.value = pool
  txItem.value = item
  txEditing.value = null
  const defaultHold =
    item.asset_type !== 'OFF_FUND'
      ? 0
      : item.share_class === 'A'
        ? 30
        : item.default_hold_days ?? 7
  Object.assign(txForm, {
    direction,
    trade_date: todayDate.value,
    before_cutoff: true,
    confirm_date: '',
    amount: direction === 'BUY' ? pool.pool.layer_amount : Math.min(pool.pool.layer_amount, item.eligible_sell_amount || pool.pool.layer_amount),
    min_hold_days: defaultHold,
    note: '',
    update_value: true,
  })
  txOpen.value = true
}

function openEditTx(pool: FundPoolView, item: FundItemView, tx: FundTx) {
  modalError.value = ''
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
  modalError.value = ''
  const amt = parseRequiredNum(txForm.amount)
  if (amt == null || amt <= 0) {
    modalError.value = '金额请填写大于 0 的数字'
    return
  }
  if (!txForm.trade_date) {
    modalError.value = '请选择下单日期'
    return
  }
  busy.value = true
  error.value = ''
  try {
    if (txEditing.value) {
      await fundApi.patchTx(txEditing.value.id, {
        trade_date: txForm.trade_date,
        before_cutoff: txForm.before_cutoff,
        confirm_date: txForm.confirm_date || undefined,
        amount: amt,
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
        amount: amt,
        min_hold_days: txForm.min_hold_days,
        note: txForm.note,
        update_value: txForm.update_value,
      })
      note.value = txForm.direction === 'BUY' ? '已记买入' : '已记卖出'
    }
    txOpen.value = false
    await load(false)
  } catch (e) {
    modalError.value = (e as Error).message
  } finally {
    busy.value = false
  }
}

function removeTx(tx: FundTx) {
  modalError.value = ''
  deleteTxTarget.value = tx
  deleteTxAdjust.value = true
  deleteTxOpen.value = true
}

async function confirmRemoveTx() {
  if (!deleteTxTarget.value || busy.value) return
  const tx = deleteTxTarget.value
  const adjust = deleteTxAdjust.value
  busy.value = true
  modalError.value = ''
  error.value = ''
  try {
    await fundApi.deleteTx(tx.id, adjust)
    deleteTxOpen.value = false
    deleteTxTarget.value = null
    note.value = adjust
      ? `已删除记录并${tx.direction === 'BUY' ? '扣回' : '加回'}持仓 ¥${money(tx.amount)}`
      : '已删除记录（持仓金额保持不变）'
    await load(false)
  } catch (e) {
    modalError.value = (e as Error).message
  } finally {
    busy.value = false
  }
}

function normalizeNumStr(val: string | number | null | undefined): string {
  return String(val ?? '')
    .trim()
    .replace(/[－—–]/g, '-')
    .replace(/＋/g, '+')
    .replace(/[,，\s¥￥]/g, '')
    .replace(/。/g, '.')
}

function parseRequiredNum(val: string | number | null | undefined): number | null {
  const clean = normalizeNumStr(val)
  if (!clean) return null
  const n = Number(clean)
  return Number.isFinite(n) ? n : null
}

function parseOptionalNum(val: string | number | null | undefined): { ok: boolean; value: number | null } {
  const clean = normalizeNumStr(val)
  if (!clean) return { ok: true, value: null }
  const n = Number(clean)
  return Number.isFinite(n) ? { ok: true, value: n } : { ok: false, value: null }
}

function poolDisplayPct(entry: FundPoolView): number | null {
  if (entry.metrics.pool_change_pct != null) return entry.metrics.pool_change_pct
  return entry.reference_quote ? entry.reference_quote.change_pct : null
}

// Sync single item & batch calibrate all positions
function openSync(item: FundItemView) {
  modalError.value = ''
  syncItemRef.value = item
  syncForm.current_value = String(item.current_value)
  syncForm.cumulative_profit = String(item.cumulative_profit)
  syncForm.today_profit = item.settled_today_profit != null ? String(item.settled_today_profit) : ''
  syncForm.aligned_to_today = isClosed.value || hasTodayOfficialNav.value || Boolean(item.settled_today)
  syncOpen.value = true
}

async function saveSync() {
  if (!syncItemRef.value || busy.value) return
  modalError.value = ''
  const curVal = parseRequiredNum(syncForm.current_value)
  if (curVal == null || curVal < 0) {
    modalError.value = '当前持有金额请填写 ≥ 0 的数字'
    return
  }
  const cumProfit = parseRequiredNum(syncForm.cumulative_profit)
  if (cumProfit == null) {
    modalError.value = '持有收益请填写有效数字（亏损请填负数，如 -304.07）'
    return
  }
  const todayParsed = syncForm.aligned_to_today ? parseOptionalNum(syncForm.today_profit) : { ok: true, value: null }
  if (!todayParsed.ok) {
    modalError.value = '今日收益格式不正确（可留空自动算）'
    return
  }
  busy.value = true
  error.value = ''
  try {
    const res = await fundApi.syncItem(syncItemRef.value.id, {
      current_value: curVal,
      cumulative_profit: cumProfit,
      today_profit: todayParsed.value,
      aligned_to_today: syncForm.aligned_to_today,
    })
    if (res.dashboard) {
      data.value = res.dashboard
    } else {
      await load(false)
    }
    syncOpen.value = false
    note.value = syncForm.aligned_to_today ? '已对齐今日持仓，次日起自动复利滚算' : '已按昨日基数校对持仓'
  } catch (e) {
    modalError.value = (e as Error).message
  } finally {
    busy.value = false
  }
}

function openCalibrate() {
  if (!data.value) return
  modalError.value = ''
  const rows: typeof calibrateRows.value = []
  for (const p of data.value.pools) {
    for (const it of p.items) {
      if (!it.enabled) continue
      rows.push({
        item_id: it.id,
        pool_name: poolShortName(p.pool.name),
        name: it.name,
        code: it.fund_code || it.proxy_etf_code.split('.')[0],
        settled_date: it.settled_date ?? null,
        current_value: String(it.current_value),
        cumulative_profit: String(it.cumulative_profit),
        today_profit: it.settled_today_profit != null ? String(it.settled_today_profit) : '',
      })
    }
  }
  calibrateRows.value = rows
  calibrateAlignedToday.value = isClosed.value || hasTodayOfficialNav.value
  calibrateOpen.value = true
}

async function saveCalibrate() {
  if (busy.value || !calibrateRows.value.length) return
  modalError.value = ''
  const payloadItems: { item_id: number; current_value: number; cumulative_profit: number; today_profit?: number | null }[] = []
  for (const r of calibrateRows.value) {
    const curVal = parseRequiredNum(r.current_value)
    if (curVal == null || curVal < 0) {
      modalError.value = `「${r.name}」持有金额请填写 ≥ 0 的数字`
      return
    }
    const cumProfit = parseRequiredNum(r.cumulative_profit)
    if (cumProfit == null) {
      modalError.value = `「${r.name}」持有收益请填写有效数字（亏损填负数）`
      return
    }
    const tp = calibrateAlignedToday.value ? parseOptionalNum(r.today_profit) : { ok: true, value: null }
    if (!tp.ok) {
      modalError.value = `「${r.name}」今日收益格式不正确（可留空自动算）`
      return
    }
    payloadItems.push({
      item_id: r.item_id,
      current_value: curVal,
      cumulative_profit: cumProfit,
      today_profit: tp.value,
    })
  }
  busy.value = true
  error.value = ''
  try {
    const res = await fundApi.calibratePositions({
      aligned_to_today: calibrateAlignedToday.value,
      items: payloadItems,
    })
    data.value = res.dashboard
    calibrateOpen.value = false
    note.value = `已对齐 ${res.updated} 只标的至 ${res.settled_date.slice(5)}，次日起自动复利滚算`
  } catch (e) {
    modalError.value = (e as Error).message
  } finally {
    busy.value = false
  }
}

// Item modal & instant multi-asset lookup
function openItemModal(poolId: number, item: FundItemView | null) {
  modalError.value = ''
  itemEditing.value = item
  lookupQuery.value = ''
  lookupHits.value = []
  lookupMsg.value = ''
  Object.assign(itemForm, {
    pool_id: item?.pool_id ?? poolId,
    name: item?.name ?? '',
    asset_type: (item?.asset_type ?? 'OFF_FUND') as AssetType,
    market: (item?.market ?? 'CN') as MarketSession,
    confirm_days: item?.confirm_days ?? 1,
    position_ratio: item?.position_ratio ?? null,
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

function selectAssetType(atype: AssetType) {
  itemForm.asset_type = atype
  if (atype === 'OFF_FUND') {
    itemForm.confirm_days = itemForm.market === 'HK' || itemForm.market === 'US' ? 2 : 1
    itemForm.share_class = itemForm.share_class === 'A' ? 'A' : 'C'
    itemForm.default_hold_days = itemForm.share_class === 'A' ? 30 : 7
  } else if (atype === 'ETF') {
    itemForm.market = 'CN'
    itemForm.confirm_days = 0
    itemForm.share_class = 'ETF'
    itemForm.default_hold_days = 0
    itemForm.fund_code = ''
  } else if (atype === 'A_STOCK') {
    itemForm.market = 'CN'
    itemForm.confirm_days = 0
    itemForm.share_class = 'OTHER'
    itemForm.default_hold_days = 0
    itemForm.fund_code = ''
  } else if (atype === 'HK_STOCK') {
    itemForm.market = 'HK'
    itemForm.confirm_days = 0
    itemForm.share_class = 'OTHER'
    itemForm.default_hold_days = 0
    itemForm.fund_code = ''
  }
}

async function runAssetLookup() {
  const q = lookupQuery.value.trim()
  if (!q || lookupBusy.value) return
  lookupBusy.value = true
  lookupMsg.value = ''
  try {
    const hits = await fundApi.lookup(q)
    lookupHits.value = hits
    if (!hits.length) lookupMsg.value = '未找到匹配标的，可直接手动填写代码'
  } catch (e) {
    lookupMsg.value = (e as Error).message
  } finally {
    lookupBusy.value = false
  }
}

function applyLookupHit(hit: LookupAssetItem) {
  itemForm.asset_type = hit.asset_type
  itemForm.name = hit.name
  itemForm.fund_code = hit.fund_code
  itemForm.proxy_etf_code = hit.proxy_etf_code
  itemForm.proxy_etf_name = hit.proxy_etf_name
  itemForm.share_class = hit.share_class
  itemForm.market = hit.market
  itemForm.confirm_days = hit.confirm_days
  itemForm.default_hold_days = hit.default_hold_days
  itemForm.position_ratio = hit.position_ratio
  lookupHits.value = []
  lookupMsg.value = hit.position_ratio
    ? `已识别：${hit.badge}（穿透仓位 ${Math.round(hit.position_ratio * 100)}%）`
    : `已识别：${hit.badge}`
}

async function saveItem() {
  if (busy.value) return
  modalError.value = ''
  if (!itemForm.name.trim()) {
    modalError.value = '请填写标的名称'
    return
  }
  if (itemForm.asset_type === 'OFF_FUND' && !itemForm.fund_code.trim() && !itemForm.proxy_etf_code.trim()) {
    modalError.value = '场外基金请填写 6 位基金代码（或兜底 ETF 代码）'
    return
  }
  if (itemForm.asset_type !== 'OFF_FUND' && !itemForm.proxy_etf_code.trim()) {
    modalError.value = '请填写证券/ETF 代码'
    return
  }
  busy.value = true
  error.value = ''
  try {
    const payload: Record<string, unknown> = {
      pool_id: itemForm.pool_id,
      name: itemForm.name.trim(),
      asset_type: itemForm.asset_type,
      market: itemForm.market,
      confirm_days: itemForm.confirm_days,
      fund_code: itemForm.fund_code,
      share_class: itemForm.share_class,
      proxy_etf_code: itemForm.proxy_etf_code,
      proxy_etf_name: itemForm.proxy_etf_name,
      default_hold_days: itemForm.default_hold_days,
      current_value: itemForm.current_value,
      cumulative_profit: itemForm.cumulative_profit,
      notes: itemForm.notes,
      enabled: itemForm.enabled,
    }
    if (itemForm.position_ratio != null && itemForm.position_ratio > 0.05) {
      payload.position_ratio = itemForm.position_ratio
    }
    if (itemEditing.value) {
      await fundApi.patchItem(itemEditing.value.id, payload)
      note.value = '标的已更新'
    } else {
      await fundApi.createItem(payload)
      note.value = '已添加标的'
    }
    itemOpen.value = false
    await load(true)
  } catch (e) {
    modalError.value = (e as Error).message
  } finally {
    busy.value = false
  }
}

async function removeItem(item: FundItemView) {
  if (busy.value) return
  try {
    await showConfirmDialog({
      title: '删除标的',
      message: `移除「${item.name}」及下属交易记录？`,
      confirmButtonText: '删除',
      cancelButtonText: '取消',
    })
  } catch {
    return
  }
  busy.value = true
  modalError.value = ''
  try {
    await fundApi.deleteItem(item.id)
    itemOpen.value = false
    note.value = '已移除标的'
    await load(false)
  } catch (e) {
    modalError.value = (e as Error).message
  } finally {
    busy.value = false
  }
}

// Pool & Custom Rules modal
async function ensurePresets() {
  if (Object.keys(presets.value).length) return
  try {
    presets.value = await fundApi.presets()
  } catch {
    // fallback built-in
  }
}

function openPoolModal(p: FundPoolView | null, expandRules = false) {
  modalError.value = ''
  poolEditing.value = p
  showRuleEditor.value = expandRules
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
  Object.assign(ruleDraft, cloneRules(p?.pool.rules))
  poolOpen.value = true
  void ensurePresets()
}

async function applyRulePreset(key: string) {
  await ensurePresets()
  const chosen = presets.value[key]
  Object.assign(ruleDraft, cloneRules(chosen))
  ruleDraft.preset = key
}

function addBuyTier() {
  ruleDraft.buy_tiers.push({ drop_gte: 3, add_min: 1, add_max: 1 })
  ruleDraft.preset = 'custom'
}

function removeBuyTier(idx: number) {
  ruleDraft.buy_tiers.splice(idx, 1)
  ruleDraft.preset = 'custom'
}

function addSellTier() {
  ruleDraft.sell_tiers.push({ rise_gte: 3, mode: 'LAYER', value: 1, label: '' })
  ruleDraft.preset = 'custom'
}

function removeSellTier(idx: number) {
  ruleDraft.sell_tiers.splice(idx, 1)
  ruleDraft.preset = 'custom'
}

async function savePool() {
  if (busy.value) return
  modalError.value = ''
  const name = poolForm.name.trim()
  if (!name) {
    modalError.value = '请填写方向名称'
    return
  }
  const totalBudget = parseRequiredNum(poolForm.total_budget)
  if (totalBudget == null || totalBudget <= 0) {
    modalError.value = '满仓预算请填写大于 0 的金额'
    return
  }
  const totalLayers = Math.round(parseRequiredNum(poolForm.total_layers) ?? 0)
  if (totalLayers < 1 || totalLayers > 100) {
    modalError.value = '总层数请在 1 ~ 100 之间'
    return
  }
  const maxBuyLayers = parseRequiredNum(poolForm.max_buy_layers)
  const safeMinLayers = parseRequiredNum(poolForm.safe_min_layers)
  const dailyTargetLayers = parseRequiredNum(poolForm.daily_target_layers)
  const profitTakeRatio = parseRequiredNum(poolForm.profit_take_ratio)
  if (maxBuyLayers == null || maxBuyLayers <= 0 || maxBuyLayers > 100) {
    modalError.value = '加仓上限层数请填写大于 0 的数字'
    return
  }
  if (safeMinLayers == null || safeMinLayers < 0 || safeMinLayers > 100) {
    modalError.value = '安全仓下限层数请填写 ≥ 0 的数字'
    return
  }
  if (dailyTargetLayers == null || dailyTargetLayers < 0 || dailyTargetLayers > 100) {
    modalError.value = '日常仓层数请填写 ≥ 0 的数字'
    return
  }
  if (profitTakeRatio == null || profitTakeRatio <= 0 || profitTakeRatio > 10) {
    modalError.value = '保收益比例请填写如 0.25（代表 25%）'
    return
  }

  busy.value = true
  error.value = ''
  try {
    const cleanRules: PoolRules = {
      preset: ruleDraft.preset || 'custom',
      only_sell_eligible: ruleDraft.only_sell_eligible,
      safe_guard_enabled: ruleDraft.safe_guard_enabled,
      profit_take_enabled: ruleDraft.profit_take_enabled,
      mild_dip_layers: Number(ruleDraft.mild_dip_layers) || 0,
      buy_tiers: ruleDraft.buy_tiers.map((t) => ({
        drop_gte: Number(t.drop_gte),
        add_min: Number(t.add_min),
        add_max: Math.max(Number(t.add_min), Number(t.add_max)),
      })),
      sell_tiers: ruleDraft.sell_tiers.map((t) => ({
        rise_gte: Number(t.rise_gte),
        mode: t.mode,
        value: Number(t.value),
        label: t.label || '',
      })),
    }
    const payload = {
      name,
      total_budget: totalBudget,
      total_layers: totalLayers,
      max_buy_layers: maxBuyLayers,
      safe_min_layers: safeMinLayers,
      safe_max_layers: Math.max(safeMinLayers, Number(poolForm.safe_max_layers) || safeMinLayers + 1),
      daily_target_layers: dailyTargetLayers,
      profit_take_ratio: profitTakeRatio,
      profit_warn_ratio: Number((profitTakeRatio * 0.9).toFixed(4)),
      base_layers: Number(poolForm.base_layers) || 1,
      notes: poolForm.notes,
      enabled: poolForm.enabled,
      rules: cleanRules,
    }
    if (poolEditing.value) {
      const res = await fundApi.patchPool(poolEditing.value.pool.id, payload)
      if (res.dashboard) {
        data.value = res.dashboard
      } else {
        await load(false)
      }
      poolOpen.value = false
      note.value = `已保存「${poolShortName(name)}」`
    } else {
      const res = await fundApi.createPool(payload)
      if (res.dashboard) {
        data.value = res.dashboard
      } else {
        await load(false)
      }
      poolOpen.value = false
      note.value = `已新增方向「${poolShortName(name)}」`
      await nextTick()
      if (data.value) selectCard(data.value.pools.length - 1)
    }
  } catch (e) {
    modalError.value = (e as Error).message
  } finally {
    busy.value = false
  }
}

async function removePool(p: FundPoolView) {
  if (busy.value) return
  try {
    await showConfirmDialog({
      title: '删除方向',
      message: p.items.length
        ? `确认删除「${p.pool.name}」及下属 ${p.items.length} 只标的与记录？删除后不可恢复。`
        : `确认删除空方向「${p.pool.name}」？`,
      confirmButtonText: '确认删除',
      confirmButtonColor: '#dc2626',
      cancelButtonText: '取消',
    })
  } catch {
    return
  }
  busy.value = true
  modalError.value = ''
  try {
    const res = await fundApi.deletePool(p.pool.id)
    if (res.dashboard) {
      data.value = res.dashboard
    } else {
      await load(false)
    }
    const len = data.value?.pools.length ?? 0
    if (activeIndex.value >= len) {
      activeIndex.value = Math.max(0, len - 1)
    }
    poolOpen.value = false
    note.value = `已删除方向「${poolShortName(p.pool.name)}」`
  } catch (e) {
    modalError.value = (e as Error).message
  } finally {
    busy.value = false
  }
}

// Settings, WeChat SendKey, Password & Privacy Export/Delete
function openSipList() {
  modalError.value = ''
  sipListOpen.value = true
}

function defaultSipStartDate(itemId: number): string {
  const opt = allFundOptions.value.find((o) => o.id === itemId)
  const hhmm = (data.value?.as_of || '').slice(11, 16)
  if (opt?.marketHoliday || !data.value?.is_trading_day || isClosed.value || hhmm >= '14:50' || opt?.settledToday) {
    return opt?.nextTradingDate || nextTradingDate.value
  }
  return todayDate.value
}

function openSipForItem(item: FundItemView) {
  const existing = item.sip_plans || []
  if (existing.length === 1) {
    openSipEditor(existing[0])
    return
  }
  if (existing.length > 1) {
    openSipList()
    return
  }
  openSipEditor(null, item.id)
}

function openSipEditor(plan: FundSipPlan | null, presetItemId?: number) {
  modalError.value = ''
  sipEditing.value = plan
  if (plan) {
    Object.assign(sipForm, {
      fund_item_id: plan.fund_item_id,
      amount: String(plan.amount),
      frequency: plan.frequency,
      weekday: plan.weekday || 1,
      day_of_month: String(plan.day_of_month || 1),
      start_date: plan.start_date,
      note: plan.note || '',
      enabled: plan.enabled,
    })
  } else {
    const chosenId = presetItemId || allFundOptions.value[0]?.id || 0
    Object.assign(sipForm, {
      fund_item_id: chosenId,
      amount: '100',
      frequency: 'WEEKLY' as SipFrequency,
      weekday: Math.min(5, Math.max(1, new Date().getDay() || 1)),
      day_of_month: '15',
      start_date: defaultSipStartDate(chosenId),
      note: '',
      enabled: true,
    })
  }
  sipListOpen.value = false
  sipFormOpen.value = true
}

async function saveSipPlan() {
  if (busy.value) return
  modalError.value = ''
  if (!sipForm.fund_item_id) {
    modalError.value = '请先在方向卡片里添加至少一只标的'
    return
  }
  const amt = parseRequiredNum(sipForm.amount)
  if (amt == null || amt <= 0) {
    modalError.value = '每期定投金额请填写大于 0 的数字'
    return
  }
  const dom = Math.round(parseRequiredNum(sipForm.day_of_month) ?? 0)
  if (sipForm.frequency === 'MONTHLY' && (dom < 1 || dom > 31)) {
    modalError.value = '每月扣款日请填写 1 ~ 31 之间的整数'
    return
  }
  if (!sipForm.start_date) {
    modalError.value = '请选择首次生效日期'
    return
  }
  busy.value = true
  error.value = ''
  try {
    const payload = {
      fund_item_id: sipForm.fund_item_id,
      amount: amt,
      frequency: sipForm.frequency,
      weekday: sipForm.weekday,
      day_of_month: sipForm.frequency === 'MONTHLY' ? dom : 1,
      start_date: sipForm.start_date,
      note: sipForm.note.trim(),
      enabled: sipForm.enabled,
    }
    if (sipEditing.value) {
      const res = await fundApi.patchSip(sipEditing.value.id, payload)
      if (res.dashboard) data.value = res.dashboard
      else await load(false)
      sipFormOpen.value = false
      note.value = `已更新定投（下次 ${res.next_run_date?.slice(5) || ''} 自动记账）`
    } else {
      const res = await fundApi.createSip(payload)
      if (res.dashboard) data.value = res.dashboard
      else await load(false)
      sipFormOpen.value = false
      note.value =
        res.total_runs > 0
          ? `定投已开启并记入今日 ¥${shortMoney(amt)}，下次 ${res.next_run_date?.slice(5) || ''}`
          : `定投已开启，将于 ${res.next_run_date?.slice(5) || ''} 起自动记账`
    }
  } catch (e) {
    modalError.value = (e as Error).message
  } finally {
    busy.value = false
  }
}

async function toggleSipEnabled(plan: FundSipPlan, nextVal: boolean) {
  if (busy.value) return
  busy.value = true
  modalError.value = ''
  try {
    const res = await fundApi.patchSip(plan.id, { enabled: nextVal })
    if (res.dashboard) data.value = res.dashboard
    else await load(false)
    note.value = nextVal ? `已恢复「${plan.item_name}」定投` : `已暂停「${plan.item_name}」定投`
  } catch (e) {
    modalError.value = (e as Error).message
  } finally {
    busy.value = false
  }
}

async function skipNextSipPlan(plan: FundSipPlan) {
  if (busy.value) return
  try {
    await showConfirmDialog({
      title: '跳过下期定投',
      message: `跳过「${plan.item_name}」在 ${plan.next_run_date.slice(5)} 的 ¥${shortMoney(plan.amount)} 定投，直接顺延到下一周期？`,
      confirmButtonText: '确认跳过',
      cancelButtonText: '取消',
    })
  } catch {
    return
  }
  busy.value = true
  modalError.value = ''
  try {
    const res = await fundApi.skipNextSip(plan.id)
    if (res.dashboard) data.value = res.dashboard
    else await load(false)
    note.value = `已跳过 ${res.skipped_date.slice(5)} 定投，下次 ${res.next_run_date?.slice(5) || ''}`
  } catch (e) {
    modalError.value = (e as Error).message
  } finally {
    busy.value = false
  }
}

async function undoLastSipPlan(plan: FundSipPlan) {
  if (busy.value || !plan.last_run_date) return
  try {
    await showConfirmDialog({
      title: '撤销该期自动定投',
      message: `若支付宝当天暂停/限购未实际扣款，将撤销「${plan.item_name}」${plan.last_run_date.slice(5)} 自动记入的定投，并从当前持仓金额中扣回对应金额。`,
      confirmButtonText: '确认撤销',
      confirmButtonColor: '#d97706',
      cancelButtonText: '取消',
    })
  } catch {
    return
  }
  busy.value = true
  modalError.value = ''
  try {
    const res = await fundApi.undoLastSip(plan.id)
    if (res.dashboard) data.value = res.dashboard
    else await load(false)
    note.value = `已撤销 ${res.undone_date.slice(5)} 定投并扣回 ¥${shortMoney(res.undone_amount)}`
  } catch (e) {
    modalError.value = (e as Error).message
  } finally {
    busy.value = false
  }
}

async function removeSipPlan(plan: FundSipPlan) {
  if (busy.value) return
  try {
    await showConfirmDialog({
      title: '删除定投计划',
      message: `删除「${plan.item_name}」的${plan.schedule_label} ¥${shortMoney(plan.amount)} 定投？已自动记入的历史买入记录会保留。`,
      confirmButtonText: '确认删除',
      confirmButtonColor: '#dc2626',
      cancelButtonText: '取消',
    })
  } catch {
    return
  }
  busy.value = true
  modalError.value = ''
  try {
    const res = await fundApi.deleteSip(plan.id)
    if (res.dashboard) data.value = res.dashboard
    else await load(false)
    sipFormOpen.value = false
    note.value = '已删除定投计划'
  } catch (e) {
    modalError.value = (e as Error).message
  } finally {
    busy.value = false
  }
}

function openSettings() {
  if (!data.value) return
  modalError.value = ''
  Object.assign(settingsForm, data.value.settings)
  const keys = Array.from(new Set((data.value.pools || []).map((p) => p.pool.rules?.preset || '77')))
  if (keys.length === 1 && DISCIPLINE_PRESET_OPTIONS.some((o) => o.key === keys[0])) {
    selectedGlobalPreset.value = keys[0] as DisciplinePresetKey
  } else {
    selectedGlobalPreset.value = '77'
  }
  sendkeyInput.value = ''
  showWechatGuide.value = !data.value.status.sendkey_configured
  showPwdChange.value = false
  pwdForm.old_password = ''
  pwdForm.new_password = ''
  disciplineOpen.value = false
  settingsOpen.value = true
}

async function applyGlobalPreset() {
  if (busy.value) return
  const poolCount = data.value?.pools.length || 0
  if (!poolCount) {
    modalError.value = '请先至少创建一个投资方向后再应用纪律'
    return
  }
  modalError.value = ''
  busy.value = true
  error.value = ''
  try {
    const res = await fundApi.applyPreset({ preset: selectedGlobalPreset.value })
    const hit = DISCIPLINE_PRESET_OPTIONS.find((o) => o.key === selectedGlobalPreset.value)
    note.value = `已将「${hit?.title || selectedGlobalPreset.value}」应用到全部 ${res.updated_count} 个方向（持仓与预算不变）`
    await load(false)
  } catch (e) {
    modalError.value = (e as Error).message
  } finally {
    busy.value = false
  }
}

async function saveSendkey() {
  if (busy.value) return
  modalError.value = ''
  busy.value = true
  error.value = ''
  try {
    await fundApi.updateSendkey(sendkeyInput.value.trim())
    sendkeyInput.value = ''
    note.value = '个人微信 SendKey 已加密保存'
    await load(false)
  } catch (e) {
    modalError.value = (e as Error).message
  } finally {
    busy.value = false
  }
}

async function savePasswordChange() {
  if (busy.value) return
  modalError.value = ''
  busy.value = true
  error.value = ''
  try {
    await fundApi.changePassword({ old_password: pwdForm.old_password, new_password: pwdForm.new_password })
    pwdForm.old_password = ''
    pwdForm.new_password = ''
    showPwdChange.value = false
    note.value = '登录密码已修改'
  } catch (e) {
    modalError.value = (e as Error).message
  } finally {
    busy.value = false
  }
}

async function saveSettings() {
  if (busy.value) return
  modalError.value = ''
  busy.value = true
  error.value = ''
  try {
    await fundApi.updateSettings({
      notifications_enabled: settingsForm.notifications_enabled,
      report_time: settingsForm.report_time,
      daily_limit: settingsForm.daily_limit,
      discipline_notice: settingsForm.discipline_notice,
      nickname: settingsForm.nickname,
    })
    settingsOpen.value = false
    note.value = '设置已保存'
    await load(false)
  } catch (e) {
    modalError.value = (e as Error).message
  } finally {
    busy.value = false
  }
}

async function exportMyData() {
  try {
    const bundle = await fundApi.exportData()
    const blob = new Blob([JSON.stringify(bundle, null, 2)], { type: 'application/json' })
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = `fund-radar-backup-${todayDate.value}.json`
    link.click()
    URL.revokeObjectURL(url)
    note.value = '已导出个人持仓 JSON 备份'
  } catch (e) {
    error.value = (e as Error).message
  }
}

async function deleteMyAccount() {
  const pwd = window.prompt('请输入当前登录密码以确认永久注销账号并清空所有数据：')
  if (!pwd) return
  try {
    await fundApi.deleteAccount(pwd)
    settingsOpen.value = false
    emit('accountDeleted')
  } catch (e) {
    error.value = (e as Error).message
  }
}

const copiedOops77 = ref(false)
async function copyOops77Link() {
  const url = 'https://mp.weixin.qq.com/s/mcfi9xgSnFiNWkOdX1p0jQ'
  try {
    await navigator.clipboard.writeText(url)
  } catch {
    const input = document.createElement('input')
    input.value = url
    document.body.appendChild(input)
    input.select()
    document.execCommand('copy')
    input.remove()
  }
  copiedOops77.value = true
  window.setTimeout(() => {
    copiedOops77.value = false
  }, 2600)
}

onMounted(() => {
  void load(true)
})
</script>

<template>
  <section class="fd-shell">
    <!-- 新版本首次进入单次更新速览（仅基金端展示，点「知道了」永久收起） -->
    <section v-if="showReleaseNotice" class="fd-releaseCard" aria-label="版本更新速览">
      <div class="fd-releaseHead">
        <strong>✨ v{{ currentBuild.version }} 更新速览</strong>
        <button type="button" class="fd-releaseAck" @click="dismissReleaseNotice">知道了</button>
      </div>
      <ul class="fd-releaseList">
        <li v-for="(line, idx) in currentNotes" :key="idx">
          <b v-if="splitNoteLine(line).head">{{ splitNoteLine(line).head }}：</b>{{ splitNoteLine(line).tail }}
        </li>
      </ul>
      <div class="fd-releaseFoot">
        <a class="fd-releaseGuide" href="./quickstart/?from=app">
          <van-icon aria-hidden="true" name="guide-o" />查看 3 分钟快速上手指南 ↗
        </a>
      </div>
    </section>

    <!-- 顶部极简总盈亏英雄条 + 右上角收起态「纪律」 -->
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
            <van-icon aria-hidden="true" name="bookmark-o" />纪律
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
            v-if="poolDisplayPct(entry) != null"
            class="fd-tabPct"
            :class="pnlClass(poolDisplayPct(entry))"
          >
            {{ signedPct(poolDisplayPct(entry)) }}
          </span>
          <span v-else class="fd-tabPct flat">—</span>
        </button>
        <button class="fd-tab fd-tabAdd" aria-label="新增方向" @click="openPoolModal(null)">
          <van-icon aria-hidden="true" name="plus" />
        </button>
      </div>

      <!-- 空白新手状态 -->
      <div v-if="!data.pools.length" class="panel empty">
        <h3>还没有配置方向池</h3>
        <p>新建一个投资方向（如机器人、红利、纳指），设置预算和自己的补仓止盈规则。</p>
        <button class="primary" @click="openPoolModal(null)">+ 新建第一个方向</button>
      </div>

      <!-- 名片式左右滑动卡片区 -->
      <div v-else ref="deckRef" class="fd-deck" @scroll.passive="onDeckScroll">
        <article v-for="entry in data.pools" :key="entry.pool.id" class="fd-card">
          <div class="fd-cardHead">
            <div class="fd-cardHeadLeft">
              <div class="fd-cardTitleRow">
                <h2>{{ poolShortName(entry.pool.name) }}</h2>
                <button
                  type="button"
                  class="fd-editDirBtn"
                  :aria-label="`编辑方向 ${entry.pool.name}`"
                  @click="openPoolModal(entry)"
                >
                  <van-icon aria-hidden="true" name="edit" />
                  <span>编辑</span>
                </button>
              </div>
              <div class="fd-cardSubRow">
                <span class="fd-zonePill" :class="zoneMeta(entry).zone">
                  {{ entry.metrics.current_layers.toFixed(1) }}层 · {{ zoneMeta(entry).label }}
                </span>
                <span class="fd-cardSub">
                  1层 ¥{{ shortMoney(entry.pool.layer_amount) }} · 满仓 ¥{{ shortMoney(entry.pool.total_budget) }}
                  <span v-if="entry.pool_market === 'HK'" class="fd-mktPill">港16:00收</span>
                  <span v-else-if="entry.pool_market === 'US'" class="fd-mktPill">美QDII</span>
                </span>
              </div>
            </div>
            <div class="fd-cardPnl">
              <strong :class="pnlClass(entry.metrics.est_today_profit)">
                {{ signedMoney(entry.metrics.est_today_profit) }}
              </strong>
              <span
                v-if="poolDisplayPct(entry) != null"
                class="fd-cardPct"
                :class="pnlClass(poolDisplayPct(entry))"
              >
                {{ signedPct(poolDisplayPct(entry)) }}
              </span>
              <span v-else class="fd-cardPct flat">待刷新</span>
            </div>
          </div>

          <div class="fd-actionStrip" :class="compactAction(entry).cls">
            <strong>{{ compactAction(entry).title }}</strong>
            <span>{{ compactAction(entry).sub }}</span>
          </div>

          <!-- 10 格四色分层卡尺 -->
          <div class="fd-rulerBox">
            <div class="fd-rulerHead">
              <span>仓位分层 <b>{{ entry.metrics.current_layers.toFixed(2) }} / {{ entry.pool.total_layers }}</b></span>
              <button type="button" class="fd-tinyBtn" @click="openPoolModal(entry, true)">改规则</button>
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

          <div class="fd-kpiRow">
            <div>
              <span>持有</span>
              <b>¥{{ shortMoney(entry.metrics.current_value) }}</b>
              <small v-if="!entry.metrics.all_settled_today && Math.abs(entry.metrics.est_today_profit) >= 0.01">
                含今日 ¥{{ shortMoney(entry.metrics.est_current_value) }}
              </small>
            </div>
            <div>
              <span>满7天可卖</span>
              <b class="fd-freeVal">¥{{ shortMoney(entry.metrics.eligible_sell_amount) }}</b>
              <small v-if="entry.metrics.locked_amount > 0.01">锁 ¥{{ shortMoney(entry.metrics.locked_amount) }}</small>
            </div>
            <div>
              <span>累计 / {{ Math.round(entry.pool.profit_take_ratio * 100) }}%线</span>
              <b :class="pnlClass(entry.metrics.est_cumulative_profit)">
                {{ signedMoney(entry.metrics.est_cumulative_profit) }}
              </b>
              <small>目标 ¥{{ shortMoney(entry.metrics.profit_target) }}</small>
            </div>
          </div>

          <div v-if="entry.extra_notes.length" class="fd-alerts">
            <p v-for="tip in entry.extra_notes" :key="tip">{{ tip }}</p>
          </div>

          <div class="fd-etfList">
            <div v-for="item in entry.items" :key="item.id" class="fd-etfItem">
              <button type="button" class="fd-etfRow" @click="toggleItem(item.id)">
                <div class="fd-etfLeft">
                  <strong>{{ item.name }}</strong>
                  <div class="fd-etfSubRow">
                    <span>{{ itemSubCode(item) }}</span>
                    <span v-if="itemTag(item)" class="fd-kindTag" :class="itemTag(item)!.cls">{{ itemTag(item)!.text }}</span>
                    <span v-if="itemSipBadge(item)" class="fd-kindTag sip">{{ itemSipBadge(item) }}</span>
                  </div>
                </div>
                <div class="fd-etfMid">
                  <template v-if="item.quote.ok">
                    <b>{{ formatItemPrice(item) }}</b>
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
                  <button class="fd-act sip" @click="openSipForItem(item)">定投</button>
                  <button class="fd-act" @click="openSync(item)">校对</button>
                  <button class="fd-act" @click="openItemModal(entry.pool.id, item)">映射</button>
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
            <button class="fd-tinyBtn" @click="openItemModal(entry.pool.id, null)">+ 加标的</button>
            <span class="fd-footHint">支持场外基金 / ETF / A股 / 港股</span>
          </div>
        </article>
      </div>

      <div v-if="data.pools.length > 1" class="fd-dots" aria-label="切换方向名片">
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
          {{ data.status.sendkey_configured ? `${data.settings.report_time} 微信` : '未绑微信' }}
        </span>
        <div class="fd-footerBtns">
          <button @click="openSipList">定投<em v-if="activeSipCount" class="fd-sipDot">{{ activeSipCount }}</em></button>
          <button @click="openCalibrate">校准</button>
          <button :disabled="sending" @click="sendNowReport">{{ sending ? '发送中' : '日报' }}</button>
          <button @click="openHistory">历史</button>
          <button @click="openSettings">设置</button>
        </div>
      </footer>
    </template>

    <!-- 抽屉：动态跟随当前卡片规则的「纪律」彩色速查卡 -->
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
          <h2>📌 {{ activePool ? `${poolShortName(activePool.pool.name)} · 当前纪律` : '交易纪律' }}</h2>
          <button type="button" class="iconBtn" aria-label="关闭" @click="disciplineOpen = false">
            <van-icon aria-hidden="true" name="cross" />
          </button>
        </div>

        <div v-if="activePool" class="fd-ruleCards">
          <div class="fd-rCard dip">
            <strong>大跌补仓 · {{ activePool.pool.max_buy_layers }}层封顶</strong>
            <div class="fd-rGrid">
              <template v-for="t in [...activePool.pool.rules.buy_tiers].reverse()" :key="t.drop_gte">
                <span>跌 ≥ {{ t.drop_gte }}%</span><b>{{ formatBuyTier(t) }}</b>
              </template>
            </div>
          </div>

          <div class="fd-rCard rally">
            <strong>大涨止盈 · {{ activePool.pool.rules.only_sell_eligible ? '仅卖满7天' : '不限天数' }}</strong>
            <div v-if="activePool.pool.rules.sell_tiers.length" class="fd-rGrid">
              <template v-for="t in [...activePool.pool.rules.sell_tiers].reverse()" :key="t.rise_gte">
                <span>涨 ≥ {{ t.rise_gte }}%</span><b>{{ formatSellTier(t) }}</b>
              </template>
            </div>
            <p v-else>
              日常大涨 <b>不小卖</b>，保留筹码等待累计赚满 <b>{{ Math.round(activePool.pool.profit_take_ratio * 100) }}%</b> 一键清到底仓。
            </p>
          </div>

          <div class="fd-rCard safe">
            <strong>安全底仓 &amp; 保收益线</strong>
            <p v-if="activePool.pool.rules.safe_guard_enabled">
              <b>≤ {{ activePool.pool.safe_min_layers }} 层</b>无论涨多少一律不减仓。
            </p>
            <p v-if="activePool.pool.rules.profit_take_enabled">
              累计赚满预算 <b>{{ Math.round(activePool.pool.profit_take_ratio * 100) }}%（¥{{ shortMoney(activePool.metrics.profit_target) }}）</b>
              一键清到 <b>{{ activePool.pool.base_layers }} 层底仓（¥{{ shortMoney(activePool.metrics.base_amount) }}）</b>。
            </p>
          </div>

          <div class="fd-rCard rebound">
            <strong>仓位节奏</strong>
            <p>
              安全仓 <b>{{ activePool.pool.safe_min_layers }}~{{ activePool.pool.safe_max_layers }} 层</b> ｜ 日常
              <b>{{ activePool.pool.daily_target_layers }} 层</b> ｜ 加到 <b>{{ activePool.pool.max_buy_layers }} 层</b>博完反弹回收到日常仓。
            </p>
          </div>
          <div class="fd-originNote">
            默认「77 纪律」灵感参考公众号
            <button type="button" class="fd-inlineCopyBtn" @click="copyOops77Link">
              {{ copiedOops77 ? '✓ 已复制链接，去微信粘贴打开' : 'Oops77 原文（点此复制链接去微信看）' }}
            </button>（版权归原作者所有）。纯个人记账与规则提醒工具，不构成任何投资建议，理财有风险，入市需谨慎。
          </div>
        </div>

        <div class="fd-ruleFoot">
          <div class="fd-footLinkGroup">
            <button class="linkBtn" @click="showFullNotice = !showFullNotice">
              {{ showFullNotice ? '收起备忘' : '查看全文' }}
            </button>
            <button type="button" class="linkBtn" @click="dataBriefOpen = true">回测数据</button>
            <a class="linkBtn" href="./quickstart/?from=app">指南 ↗</a>
            <a class="linkBtn" href="./backtest/?from=app">回测 ↗</a>
          </div>
          <div class="fd-footActGroup">
            <button v-if="activePool" class="secondary compactBtn" @click="disciplineOpen = false; openPoolModal(activePool); showRuleEditor = true">
              自定义规则
            </button>
            <button class="secondary compactBtn" @click="openSettings">微信/公告</button>
          </div>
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
      <form class="sheet" novalidate @submit.prevent="saveTx">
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

        <label>金额（元）<input v-model="txForm.amount" type="number" step="any" min="0.01" inputmode="decimal" required /></label>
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
        <div v-if="!txItem || txItem.confirm_days > 0" class="line">
          <span>{{ txItem?.confirm_days === 2 ? '15:00 前下单（QDII T+2确认）' : '15:00 前下单（T+1确认）' }}</span>
          <van-switch v-model="txForm.before_cutoff" size="22px" />
        </div>
        <label>确认日 <small>留空自动算</small><input v-model="txForm.confirm_date" type="date" /></label>
        <label>备注 <small>选填</small><input v-model="txForm.note" maxlength="200" /></label>
        <div class="line">
          <span>自动同步更新当前持有金额</span>
          <van-switch v-model="txForm.update_value" size="22px" />
        </div>
        <p v-if="modalError" class="fd-modalErr" role="alert">{{ modalError }}</p>
        <button class="primary wide" :disabled="busy">{{ busy ? '保存中…' : '保存' }}</button>
      </form>
    </van-popup>

    <!-- 弹窗：删除交易记录（默认同步扣回/加回持仓金额） -->
    <van-popup
      :show="deleteTxOpen"
      position="bottom"
      round
      safe-area-inset-bottom
      @click-overlay="!busy && (deleteTxOpen = false)"
    >
      <div v-if="deleteTxTarget" class="sheet">
        <div class="sectionTitle">
          <h2>删除交易记录</h2>
          <button type="button" class="iconBtn" aria-label="关闭" @click="deleteTxOpen = false">
            <van-icon aria-hidden="true" name="cross" />
          </button>
        </div>
        <p class="meta">
          {{ deleteTxTarget.trade_date }} {{ deleteTxTarget.direction === 'BUY' ? '买入' : '卖出' }} ¥{{ money(deleteTxTarget.amount) }}
          <template v-if="deleteTxTarget.note"> · {{ deleteTxTarget.note }}</template>
        </p>
        <div class="fd-alignBox">
          <div class="line">
            <span>同步{{ deleteTxTarget.direction === 'BUY' ? '从持仓扣回' : '加回持仓' }} ¥{{ money(deleteTxTarget.amount) }}</span>
            <van-switch v-model="deleteTxAdjust" size="22px" />
          </div>
          <p class="fd-alignTip">
            {{
              deleteTxAdjust
                ? '推荐开启：记错基金或金额时删掉这笔记录，会自动把对应金额从当前持仓金额里回滚，不会残留虚高金额。'
                : '关闭状态：仅删除这笔满 7 天批次流水，保持上方当前持仓金额不变（适合已手动校准过支付宝持仓时）。'
            }}
          </p>
        </div>
        <p v-if="modalError" class="fd-modalErr" role="alert">{{ modalError }}</p>
        <button type="button" class="fd-dangerBtn wide" :disabled="busy" @click="confirmRemoveTx">
          <van-icon aria-hidden="true" name="delete-o" />
          <span>{{ busy ? '处理中…' : deleteTxAdjust ? '确认删除并同步持仓' : '仅删除记录（不改持仓）' }}</span>
        </button>
      </div>
    </van-popup>

    <!-- 弹窗：单只校对支付宝/券商持仓 -->
    <van-popup
      :show="syncOpen"
      position="bottom"
      round
      safe-area-inset-bottom
      :style="{ maxHeight: '88dvh' }"
      @click-overlay="!busy && (syncOpen = false)"
    >
      <form class="sheet" novalidate @submit.prevent="saveSync">
        <div class="sectionTitle">
          <h2>校准单只持仓</h2>
          <button type="button" class="iconBtn" aria-label="关闭" @click="syncOpen = false">
            <van-icon aria-hidden="true" name="cross" />
          </button>
        </div>
        <p v-if="syncItemRef" class="meta">
          {{ syncItemRef.name }}<template v-if="syncItemRef.settled_date"> · 已对齐 {{ syncItemRef.settled_date.slice(5) }}</template>（不影响已有满 7 天批次）
        </p>
        <label>当前持有金额（元）<input v-model="syncForm.current_value" type="text" inputmode="decimal" autocomplete="off" placeholder="如 1200.50" /></label>
        <label>持有收益 / 累计盈亏（元，亏损填负数）<input v-model="syncForm.cumulative_profit" type="text" autocomplete="off" placeholder="如 35.65 或 -304.07" /></label>
        <label v-if="syncForm.aligned_to_today">今日收益（元）<small>留空按正式净值自动算</small>
          <input v-model="syncForm.today_profit" type="text" autocomplete="off" placeholder="留空自动算" />
        </label>
        <div class="fd-alignBox">
          <div class="line">
            <span>这组数字已包含今日收益</span>
            <van-switch v-model="syncForm.aligned_to_today" size="22px" />
          </div>
          <p class="fd-alignTip">
            {{
              syncForm.aligned_to_today
                ? '对齐到今日：今天不再重复叠加涨跌，次日起自动在此最新市值上复利计算。'
                : '按昨日收盘基数：今天盘中/收盘涨跌将直接叠加在这组金额上方。'
            }}
          </p>
        </div>
        <p v-if="modalError" class="fd-modalErr" role="alert">{{ modalError }}</p>
        <button class="primary wide" :disabled="busy">{{ busy ? '保存中…' : '保存并对齐' }}</button>
      </form>
    </van-popup>

    <!-- 弹窗：一键批量校准全部持仓与收益 -->
    <van-popup
      :show="calibrateOpen"
      position="bottom"
      round
      safe-area-inset-bottom
      :style="{ maxHeight: '92dvh' }"
      @click-overlay="!busy && (calibrateOpen = false)"
    >
      <form class="sheet" novalidate @submit.prevent="saveCalibrate">
        <div class="sectionTitle">
          <h2>一键校准持仓与收益</h2>
          <button type="button" class="iconBtn" aria-label="关闭" @click="calibrateOpen = false">
            <van-icon aria-hidden="true" name="cross" />
          </button>
        </div>
        <div class="fd-alignBox">
          <div class="line">
            <span>支付宝/券商数字已含今日收益</span>
            <van-switch v-model="calibrateAlignedToday" size="22px" />
          </div>
          <p class="fd-alignTip">
            {{
              calibrateAlignedToday
                ? '晚间净值更新后开启：今日不重复叠加，明天起自动按每日正式净值/收盘价在最新市值上复利滚算。'
                : '盘中未更新今日收益时关闭：按昨日收盘基数记录，今天涨跌将自动叠加上去。'
            }}
          </p>
        </div>

        <p v-if="!calibrateRows.length" class="meta">暂无可校准的持仓标的</p>
        <div v-else class="fd-calList">
          <div v-for="row in calibrateRows" :key="row.item_id" class="fd-calRow">
            <div class="fd-calHead">
              <strong>{{ row.name }}</strong>
              <span>{{ row.pool_name }} · {{ row.code }}<template v-if="row.settled_date"> · 齐{{ row.settled_date.slice(5) }}</template></span>
            </div>
            <div :class="calibrateAlignedToday ? 'fd-calGrid3' : 'formRow'">
              <label>持有金额<input v-model="row.current_value" type="text" inputmode="decimal" autocomplete="off" /></label>
              <label>持有收益<input v-model="row.cumulative_profit" type="text" autocomplete="off" placeholder="亏填负数" /></label>
              <label v-if="calibrateAlignedToday">今日收益<input v-model="row.today_profit" type="text" autocomplete="off" placeholder="留空自动" /></label>
            </div>
          </div>
        </div>
        <p v-if="modalError" class="fd-modalErr" role="alert">{{ modalError }}</p>
        <button class="primary wide" :disabled="busy || !calibrateRows.length">{{ busy ? '保存中…' : '保存并全部对齐' }}</button>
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
      <form class="sheet" novalidate @submit.prevent="saveItem">
        <div class="sectionTitle">
          <h2>{{ itemEditing ? '改标的映射' : '添加标的' }}</h2>
          <button type="button" class="iconBtn" aria-label="关闭" @click="itemOpen = false">
            <van-icon aria-hidden="true" name="cross" />
          </button>
        </div>

        <div class="fd-lookupBox">
          <input
            v-model.trim="lookupQuery"
            placeholder="输代码或名称自动识别（018344 / 013403 / 600519 / 00700）"
            @keydown.enter.prevent="runAssetLookup"
          />
          <button type="button" class="secondary compactBtn" :disabled="lookupBusy || !lookupQuery" @click="runAssetLookup">
            {{ lookupBusy ? '查中…' : '搜代码' }}
          </button>
        </div>
        <p v-if="lookupMsg" class="fd-lookupMsg">{{ lookupMsg }}</p>
        <div v-if="lookupHits.length" class="fd-lookupList">
          <button
            v-for="hit in lookupHits"
            :key="hit.asset_type + (hit.fund_code || hit.proxy_etf_code)"
            type="button"
            class="fd-lookupHit"
            @click="applyLookupHit(hit)"
          >
            <div>
              <strong>{{ hit.name }}</strong>
              <span>{{ hit.fund_code || hit.proxy_etf_code }}<template v-if="hit.fund_code && hit.proxy_etf_code"> · 穿透 {{ hit.proxy_etf_code }}</template></span>
            </div>
            <em>{{ hit.badge }}</em>
          </button>
        </div>

        <div class="fd-typeSeg" role="radiogroup" aria-label="标的类型">
          <button type="button" :class="{ active: itemForm.asset_type === 'OFF_FUND' }" @click="selectAssetType('OFF_FUND')">场外基金</button>
          <button type="button" :class="{ active: itemForm.asset_type === 'ETF' }" @click="selectAssetType('ETF')">场内ETF</button>
          <button type="button" :class="{ active: itemForm.asset_type === 'A_STOCK' }" @click="selectAssetType('A_STOCK')">A股</button>
          <button type="button" :class="{ active: itemForm.asset_type === 'HK_STOCK' }" @click="selectAssetType('HK_STOCK')">港股</button>
        </div>

        <label>标的名称<input v-model="itemForm.name" required maxlength="100" placeholder="如 华夏中证机器人联接 / 腾讯控股" /></label>

        <template v-if="itemForm.asset_type === 'OFF_FUND'">
          <div class="formRow">
            <label>6位基金代码<input v-model.trim="itemForm.fund_code" maxlength="16" placeholder="如 018344" /></label>
            <label>份额类别
              <select v-model="itemForm.share_class">
                <option value="C">C类（7天）</option>
                <option value="A">A类（30天）</option>
                <option value="OTHER">其他</option>
              </select>
            </label>
          </div>
          <div class="formRow">
            <label>市场时段
              <select
                v-model="itemForm.market"
                @change="itemForm.confirm_days = itemForm.market === 'HK' || itemForm.market === 'US' ? 2 : 1"
              >
                <option value="CN">A股（15:00收）</option>
                <option value="HK">港股QDII（16:00收 · 含港股节假日）</option>
                <option value="US">美股/全球QDII（T+2 · 含美股节假日）</option>
              </select>
            </label>
            <label>确认规则
              <select v-model.number="itemForm.confirm_days">
                <option :value="1">T+1 确认（国内）</option>
                <option :value="2">T+2 确认（QDII跨境）</option>
              </select>
            </label>
          </div>
          <div class="formRow">
            <label>兜底 ETF/港指 <small>选填</small><input v-model.trim="itemForm.proxy_etf_code" placeholder="选填 562500.SH" /></label>
            <label>默认满期天数<input v-model.number="itemForm.default_hold_days" type="number" min="0" max="365" required /></label>
          </div>
        </template>

        <template v-else>
          <div class="formRow">
            <label>{{ itemForm.asset_type === 'HK_STOCK' ? '港股/指数代码' : itemForm.asset_type === 'A_STOCK' ? 'A股代码' : '场内 ETF 代码' }}
              <input
                v-model.trim="itemForm.proxy_etf_code"
                required
                :placeholder="itemForm.asset_type === 'HK_STOCK' ? '00700 或 HSTECH' : itemForm.asset_type === 'A_STOCK' ? '600519 或 300750' : '562500.SH'"
              />
            </label>
            <label>市场时段
              <select v-model="itemForm.market">
                <option value="CN">A股（15:00收）</option>
                <option value="HK">港股（16:00收）</option>
              </select>
            </label>
          </div>
        </template>

        <label>所属方向
          <select v-model.number="itemForm.pool_id" required>
            <option v-for="p in data?.pools || []" :key="p.pool.id" :value="p.pool.id">{{ p.pool.name }}</option>
          </select>
        </label>
        <p v-if="modalError" class="fd-modalErr" role="alert">{{ modalError }}</p>
        <button class="primary wide" :disabled="busy">{{ busy ? '保存中…' : '保存' }}</button>
        <button v-if="itemEditing" type="button" class="fd-dangerBtn wide" :disabled="busy" @click="removeItem(itemEditing)">
          <van-icon aria-hidden="true" name="delete-o" />
          <span>删除此标的</span>
        </button>
      </form>
    </van-popup>

    <!-- 弹窗：编辑方向名称、参数、规则与删除 -->
    <van-popup
      :show="poolOpen"
      position="bottom"
      round
      safe-area-inset-bottom
      :style="{ maxHeight: '92dvh' }"
      @click-overlay="!busy && (poolOpen = false)"
    >
      <form class="sheet" novalidate @submit.prevent="savePool">
        <div class="sectionTitle">
          <h2>{{ poolEditing ? '编辑方向' : '新增方向' }}</h2>
          <button type="button" class="iconBtn" aria-label="关闭" @click="poolOpen = false">
            <van-icon aria-hidden="true" name="cross" />
          </button>
        </div>
        <label>方向名称<input v-model="poolForm.name" maxlength="60" placeholder="如 机器人 / 黄金 / 美股" /></label>
        <div class="formRow">
          <label>满仓预算（元）<input v-model="poolForm.total_budget" type="number" step="any" min="1" inputmode="decimal" /></label>
          <label>总层数<input v-model="poolForm.total_layers" type="number" step="1" min="1" max="100" inputmode="numeric" /></label>
        </div>
        <div class="formRow">
          <label>加仓上限（层）<input v-model="poolForm.max_buy_layers" type="number" step="any" min="0.5" max="100" inputmode="decimal" /></label>
          <label>安全仓下限（层）<input v-model="poolForm.safe_min_layers" type="number" step="any" min="0" max="100" inputmode="decimal" /></label>
        </div>
        <div class="formRow">
          <label>日常仓（层）<input v-model="poolForm.daily_target_layers" type="number" step="any" min="0" max="100" inputmode="decimal" /></label>
          <label>保收益比例<input v-model="poolForm.profit_take_ratio" type="number" step="any" min="0.01" max="10" inputmode="decimal" /></label>
        </div>

        <button type="button" class="fd-toggleEditor" @click="showRuleEditor = !showRuleEditor">
          <span>{{ showRuleEditor ? '收起自定义买卖阶梯' : '自定义补仓 / 止盈百分比规则（免大模型）' }}</span>
          <van-icon aria-hidden="true" :name="showRuleEditor ? 'arrow-up' : 'arrow-down'" />
        </button>

        <div v-if="showRuleEditor" class="fd-ruleEditor">
          <div class="fd-ruleBar">
            <span class="fd-ruleBarLbl">快捷切换方案</span>
            <button type="button" class="fd-dataBriefBtn" @click="dataBriefOpen = true">
              <van-icon aria-hidden="true" name="bar-chart-o" />回测数据
            </button>
          </div>
          <div class="quickChips">
            <button type="button" class="chipBtn" :class="{ activeChip: ruleDraft.preset === '77' }" @click="applyRulePreset('77')">
              77 标准
            </button>
            <button
              type="button"
              class="chipBtn"
              :class="{ activeChip: ruleDraft.preset === 'deep_swing_25' }"
              @click="applyRulePreset('deep_swing_25')"
            >
              深跌波段25%
            </button>
            <button
              type="button"
              class="chipBtn"
              :class="{ activeChip: ruleDraft.preset === '77_let_run' }"
              @click="applyRulePreset('77_let_run')"
            >
              77 放飞(≥4%)
            </button>
            <button type="button" class="chipBtn" :class="{ activeChip: ruleDraft.preset === 'grid' }" @click="applyRulePreset('grid')">
              均分网格
            </button>
            <button
              type="button"
              class="chipBtn"
              :class="{ activeChip: ruleDraft.preset === 'conservative' }"
              @click="applyRulePreset('conservative')"
            >
              保守止盈
            </button>
          </div>
          <div class="line"><span>仅卖已满期（满7天）份额</span><van-switch v-model="ruleDraft.only_sell_eligible" size="20px" /></div>
          <div class="line"><span>≤安全仓下限一律不减仓</span><van-switch v-model="ruleDraft.safe_guard_enabled" size="20px" /></div>
          <div class="line"><span>开启保收益线清到底仓</span><van-switch v-model="ruleDraft.profit_take_enabled" size="20px" /></div>

          <div class="fd-tierHead">
            <strong>大跌补仓档位</strong>
            <button type="button" class="fd-tinyBtn" @click="addBuyTier">+ 加一档</button>
          </div>
          <div v-for="(t, i) in ruleDraft.buy_tiers" :key="'b' + i" class="fd-tierRow">
            <span>跌≥</span>
            <input v-model.number="t.drop_gte" type="number" step="any" min="0.1" max="50" />
            <span>% 加</span>
            <input v-model.number="t.add_min" type="number" step="any" min="0.1" max="10" />
            <span>~</span>
            <input v-model.number="t.add_max" type="number" step="any" min="0.1" max="10" />
            <span>层</span>
            <button type="button" class="fd-tierDel" @click="removeBuyTier(i)">×</button>
          </div>

          <div class="fd-tierHead">
            <strong>大涨止盈档位</strong>
            <button type="button" class="fd-tinyBtn" @click="addSellTier">+ 加一档</button>
          </div>
          <p v-if="!ruleDraft.sell_tiers.length" class="fd-emptyTierNote">
            当前关闭日常大涨小卖，仅等待累计赚满保收益线一键清到底仓（点右上角「+ 加一档」可恢复日内止盈）。
          </p>
          <div v-for="(t, i) in ruleDraft.sell_tiers" :key="'s' + i" class="fd-tierRow sell">
            <span>涨≥</span>
            <input v-model.number="t.rise_gte" type="number" step="any" min="0.1" max="50" />
            <span>%</span>
            <select v-model="t.mode">
              <option value="LAYER">减层</option>
              <option value="FRACTION">减比例</option>
            </select>
            <input v-model.number="t.value" type="number" step="any" min="0.01" max="10" />
            <button type="button" class="fd-tierDel" @click="removeSellTier(i)">×</button>
          </div>
        </div>

        <p v-if="modalError" class="fd-modalErr" role="alert">{{ modalError }}</p>
        <button class="primary wide" :disabled="busy">{{ busy ? '保存中…' : poolEditing ? '保存修改' : '创建方向' }}</button>
        <button v-if="poolEditing" type="button" class="fd-dangerBtn wide" :disabled="busy" @click="removePool(poolEditing)">
          <van-icon aria-hidden="true" name="delete-o" />
          <span>{{ busy ? '处理中…' : `删除方向「${poolShortName(poolEditing.pool.name)}」` }}</span>
        </button>
      </form>
    </van-popup>

    <!-- 弹窗：个人账号、微信 3 步配置向导与数据隐私 -->
    <van-popup
      :show="settingsOpen"
      position="bottom"
      round
      safe-area-inset-bottom
      :style="{ maxHeight: '92dvh' }"
      @click-overlay="!busy && (settingsOpen = false)"
    >
      <div class="sheet">
        <div class="sectionTitle">
          <h2>账号、微信推送与设置</h2>
          <button type="button" class="iconBtn" aria-label="关闭" @click="settingsOpen = false">
            <van-icon aria-hidden="true" name="cross" />
          </button>
        </div>

        <!-- 1. 账号信息 -->
        <div v-if="data?.user" class="fd-setCard">
          <div class="fd-setRow">
            <span>当前账号</span>
            <b>{{ data.user.masked_phone }}（30天免登录已生效）</b>
          </div>
          <button type="button" class="fd-tinyBtn" @click="showPwdChange = !showPwdChange">
            {{ showPwdChange ? '收起修改密码' : '修改登录密码' }}
          </button>
          <form v-if="showPwdChange" class="fd-subForm" @submit.prevent="savePasswordChange">
            <input v-model="pwdForm.old_password" type="password" required placeholder="原密码" />
            <input v-model="pwdForm.new_password" type="password" required minlength="4" placeholder="新密码（至少4位）" />
            <button class="secondary compactBtn" :disabled="busy">确认改密码</button>
          </form>
        </div>

        <!-- 2. 个人微信绑定与 3 步向导 -->
        <div class="fd-setCard">
          <div class="fd-setRow">
            <span>个人微信（方糖）</span>
            <b>{{ data?.status.sendkey_configured ? `已绑定 ${data.status.sendkey_masked || ''}` : '未绑定' }}</b>
          </div>
          <div class="fd-sendkeyRow">
            <input v-model.trim="sendkeyInput" placeholder="粘贴你的 SCT... SendKey" autocomplete="off" />
            <button type="button" class="primary compactBtn" :disabled="busy || !sendkeyInput" @click="saveSendkey">保存</button>
            <button type="button" class="secondary compactBtn" :disabled="sending" @click="sendTestWechat">测微信</button>
          </div>
          <button type="button" class="fd-tinyBtn" @click="showWechatGuide = !showWechatGuide">
            {{ showWechatGuide ? '收起教程' : '1 分钟绑定微信教程（免费 5 条/天）' }}
          </button>
          <ol v-if="showWechatGuide" class="fd-wxGuide">
            <li>
              打开 <a href="https://sct.ftqq.com/" target="_blank" rel="noopener noreferrer">方糖官网 sct.ftqq.com ↗</a>，用你自己的微信扫码登录。
            </li>
            <li>在控制台点击「SendKey」复制以 <code>SCT</code> 开头的一串密钥。</li>
            <li>粘贴到上方点「保存」，再点「测微信」确认手机收到消息（密钥加密落库，仅推给你自己）。</li>
          </ol>
        </div>

        <!-- 3. 全局交易纪律方案 -->
        <div class="fd-setCard">
          <div class="fd-setRow">
            <div class="fd-setTitleGrp">
              <span>交易纪律方案</span>
              <button type="button" class="fd-dataBriefBtn" @click="dataBriefOpen = true">
                <van-icon aria-hidden="true" name="bar-chart-o" />回测数据
              </button>
            </div>
            <b>{{ activePresetSummary }}</b>
          </div>
          <div class="fd-presetGrid">
            <button
              v-for="opt in DISCIPLINE_PRESET_OPTIONS"
              :key="opt.key"
              type="button"
              class="fd-presetCard"
              :class="{ active: selectedGlobalPreset === opt.key }"
              @click="selectedGlobalPreset = opt.key"
            >
              <div class="fd-presetTop">
                <strong>{{ opt.title }}</strong>
                <span class="fd-presetBadge">{{ opt.badge }}</span>
              </div>
              <p class="fd-presetDesc">{{ opt.desc }}</p>
              <p v-if="opt.warn" class="fd-presetWarn">⚠️ {{ opt.warn }}</p>
            </button>
          </div>
          <div class="fd-presetFoot">
            <button type="button" class="primary compactBtn" :disabled="busy || !(data?.pools.length)" @click="applyGlobalPreset">
              {{ busy ? '应用中…' : '应用到全部方向' }}
            </button>
            <span class="fd-presetHint">单方向也可在「调参数」里分开混配</span>
          </div>
        </div>

        <!-- 4. 提醒时间与纪律备忘 -->
        <form @submit.prevent="saveSettings">
          <div class="line">
            <span>开启交易日自动微信日报</span>
            <van-switch v-model="settingsForm.notifications_enabled" size="22px" />
          </div>
          <div class="formRow">
            <label>提醒时间<input v-model="settingsForm.report_time" type="time" min="09:30" max="14:58" required /></label>
            <label>昵称<input v-model="settingsForm.nickname" maxlength="40" /></label>
          </div>
          <label>纪律备忘全文<textarea v-model="settingsForm.discipline_notice" rows="5" required></textarea></label>
          <p v-if="modalError" class="fd-modalErr" role="alert">{{ modalError }}</p>
          <button class="primary wide" :disabled="busy">{{ busy ? '保存中…' : '保存设置' }}</button>
        </form>

        <!-- 4. 隐私与数据自主权 + 应用版本 -->
        <div class="fd-privacyBar">
          <a class="linkBtn" href="./quickstart/?from=app">快速上手 ↗</a>
          <a class="linkBtn" href="./backtest/?from=app">量化回测 ↗</a>
          <button type="button" class="linkBtn" @click="exportMyData">导出全部数据 (JSON)</button>
          <button v-if="data?.user && !data.user.is_owner" type="button" class="linkBtn dangerLink" @click="deleteMyAccount">
            注销并清空账号
          </button>
        </div>
        <div class="fd-verBar">
          <span>版本 v{{ currentBuild.version }} · {{ currentBuild.commit.slice(0, 7) }}</span>
          <div class="fd-footActGroup">
            <button
              v-if="currentNotes.length"
              type="button"
              class="fd-tinyBtn"
              @click="reopenReleaseNotice(); settingsOpen = false"
            >
              更新说明
            </button>
            <button type="button" class="fd-tinyBtn" :disabled="checkingVersion" @click="checkVersion(true)">
              {{ checkingVersion ? '检查中…' : versionMessage === '已是最新版本' ? '已是最新' : '检查更新' }}
            </button>
          </div>
        </div>
      </div>
    </van-popup>

    <!-- 抽屉：定时定投计划列表 -->
    <van-popup
      :show="sipListOpen"
      position="bottom"
      round
      safe-area-inset-bottom
      :style="{ maxHeight: '88dvh' }"
      @click-overlay="!busy && (sipListOpen = false)"
    >
      <div class="sheet">
        <div class="sectionTitle">
          <h2>定时定投计划</h2>
          <div class="fd-footActGroup">
            <button
              type="button"
              class="primary compactBtn"
              :disabled="!allFundOptions.length"
              @click="openSipEditor(null)"
            >
              + 新建定投
            </button>
            <button type="button" class="iconBtn" aria-label="关闭" @click="sipListOpen = false">
              <van-icon aria-hidden="true" name="cross" />
            </button>
          </div>
        </div>

        <div class="fd-alignBox">
          <p class="fd-alignTip" style="margin-top: 0">
            到点自动记入买入并算满期批次，次日起自动复利（仅自动记账，不代客下单；遇 A股/港股/美股休市自动顺延；纳指等 QDII 遇官方「暂停申购」或「单日限额低于定投金额」时自动跳过本期，也可手动跳过或撤销）。
          </p>
        </div>

        <p v-if="modalError" class="fd-modalErr" role="alert">{{ modalError }}</p>

        <div v-if="!allSipPlans.length" class="fd-sipEmpty">
          <p v-if="allFundOptions.length">还没有设置定投计划，配好后不用再天天手动校准加钱。</p>
          <p v-else>请先在方向卡片中点「+ 加标的」添加基金，再设置定时定投。</p>
          <button
            v-if="allFundOptions.length"
            type="button"
            class="primary compactBtn"
            @click="openSipEditor(null)"
          >
            + 设置第一笔定投
          </button>
        </div>

        <div v-else class="fd-sipList">
          <div v-for="sp in allSipPlans" :key="sp.id" class="fd-sipCard" :class="{ paused: !sp.enabled }">
            <div class="fd-sipTop">
              <div class="fd-sipTitle">
                <strong>{{ sp.item_name }}</strong>
                <span>{{ poolShortName(sp.pool_name) }}</span>
              </div>
              <van-switch
                :model-value="sp.enabled"
                size="20px"
                :disabled="busy"
                @update:model-value="(val: boolean) => toggleSipEnabled(sp, val)"
              />
            </div>
            <div class="fd-sipMid">
              <b>¥{{ shortMoney(sp.amount) }} / {{ sp.schedule_label }}</b>
              <span class="fd-sipStat" :class="sp.enabled ? 'on' : 'off'">
                {{ sp.enabled ? '生效中' : '已暂停' }}
              </span>
            </div>
            <div v-if="sp.last_skip_date && sp.last_skip_reason" class="fd-sipSkipNote">
              ⏭️ {{ sp.last_skip_date.slice(5) }} {{ sp.last_skip_reason }}
            </div>
            <div class="fd-sipFoot">
              <span>
                下次 {{ sp.next_run_date.slice(5) }}
                <template v-if="sp.total_runs > 0"> · 已记 {{ sp.total_runs }} 期（¥{{ shortMoney(sp.total_invested) }}）</template>
                <template v-else> · 待首次自动记账</template>
              </span>
              <div class="fd-sipActs">
                <button
                  v-if="sp.enabled"
                  type="button"
                  class="fd-tinyBtn"
                  :disabled="busy"
                  @click="skipNextSipPlan(sp)"
                >
                  跳过下期
                </button>
                <button
                  v-if="sp.can_undo_last && sp.last_run_date"
                  type="button"
                  class="fd-tinyBtn fd-warnBtn"
                  :disabled="busy"
                  @click="undoLastSipPlan(sp)"
                >
                  撤销{{ sp.last_run_date.slice(5) }}
                </button>
                <button type="button" class="fd-tinyBtn" @click="openSipEditor(sp)">编辑</button>
              </div>
            </div>
          </div>
        </div>
      </div>
    </van-popup>

    <!-- 弹窗：新建 / 编辑定时定投 -->
    <van-popup
      :show="sipFormOpen"
      position="bottom"
      round
      safe-area-inset-bottom
      :style="{ maxHeight: '92dvh' }"
      @click-overlay="!busy && (sipFormOpen = false)"
    >
      <form class="sheet" novalidate @submit.prevent="saveSipPlan">
        <div class="sectionTitle">
          <h2>{{ sipEditing ? '编辑定投计划' : '新建定投计划' }}</h2>
          <button type="button" class="iconBtn" aria-label="关闭" @click="sipFormOpen = false">
            <van-icon aria-hidden="true" name="cross" />
          </button>
        </div>

        <label>定投标的
          <select
            v-model.number="sipForm.fund_item_id"
            @change="!sipEditing && (sipForm.start_date = defaultSipStartDate(sipForm.fund_item_id))"
          >
            <option v-for="opt in allFundOptions" :key="opt.id" :value="opt.id">
              {{ opt.poolName }} · {{ opt.name }}
            </option>
          </select>
        </label>

        <div class="fd-typeSeg" role="radiogroup" aria-label="定投周期">
          <button type="button" :class="{ active: sipForm.frequency === 'DAILY' }" @click="sipForm.frequency = 'DAILY'">每交易日</button>
          <button type="button" :class="{ active: sipForm.frequency === 'WEEKLY' }" @click="sipForm.frequency = 'WEEKLY'">每周</button>
          <button type="button" :class="{ active: sipForm.frequency === 'BIWEEKLY' }" @click="sipForm.frequency = 'BIWEEKLY'">每两周</button>
          <button type="button" :class="{ active: sipForm.frequency === 'MONTHLY' }" @click="sipForm.frequency = 'MONTHLY'">每月</button>
        </div>

        <div v-if="sipForm.frequency === 'WEEKLY' || sipForm.frequency === 'BIWEEKLY'" class="fd-weekChips">
          <button
            v-for="wd in [
              { v: 1, t: '周一' },
              { v: 2, t: '周二' },
              { v: 3, t: '周三' },
              { v: 4, t: '周四' },
              { v: 5, t: '周五' },
            ]"
            :key="wd.v"
            type="button"
            :class="{ active: sipForm.weekday === wd.v }"
            @click="sipForm.weekday = wd.v"
          >
            {{ wd.t }}
          </button>
        </div>

        <div v-if="sipForm.frequency === 'MONTHLY'" class="fd-monthBox">
          <label>每月几号扣款（1~31，遇月末自动取月末，遇休市顺延）
            <input v-model="sipForm.day_of_month" type="number" step="1" min="1" max="31" inputmode="numeric" />
          </label>
          <div class="quickChips" style="margin-top: 0">
            <button type="button" class="chipBtn" @click="sipForm.day_of_month = '1'">1号</button>
            <button type="button" class="chipBtn" @click="sipForm.day_of_month = '10'">10号</button>
            <button type="button" class="chipBtn" @click="sipForm.day_of_month = '15'">15号</button>
            <button type="button" class="chipBtn" @click="sipForm.day_of_month = '25'">25号</button>
            <button type="button" class="chipBtn" @click="sipForm.day_of_month = '31'">月末</button>
          </div>
        </div>

        <label>每期金额（元）
          <input v-model="sipForm.amount" type="text" inputmode="decimal" autocomplete="off" placeholder="如 100" />
        </label>
        <div class="quickChips" style="margin-top: -6px">
          <button type="button" class="chipBtn" @click="sipForm.amount = '50'">¥50</button>
          <button type="button" class="chipBtn" @click="sipForm.amount = '100'">¥100</button>
          <button type="button" class="chipBtn" @click="sipForm.amount = '200'">¥200</button>
          <button type="button" class="chipBtn" @click="sipForm.amount = '500'">¥500</button>
          <button type="button" class="chipBtn" @click="sipForm.amount = '1000'">¥1000</button>
          <button
            v-if="selectedSipOption && selectedSipOption.layerAmount > 0"
            type="button"
            class="chipBtn"
            @click="sipForm.amount = String(selectedSipOption.layerAmount)"
          >
            1层(¥{{ shortMoney(selectedSipOption.layerAmount) }})
          </button>
        </div>

        <div class="fd-startRow">
          <label style="flex: 1; margin-bottom: 0">首次生效日
            <input v-model="sipForm.start_date" type="date" />
          </label>
          <div class="fd-startQuick">
            <button
              type="button"
              class="chipBtn"
              :class="{ activeChip: sipForm.start_date === todayDate }"
              @click="sipForm.start_date = todayDate"
            >
              今天
            </button>
            <button
              type="button"
              class="chipBtn"
              :class="{ activeChip: sipForm.start_date === selectedSipNextDate }"
              @click="sipForm.start_date = selectedSipNextDate"
            >
              下一交易日
            </button>
          </div>
        </div>
        <p v-if="selectedSipOption?.marketHoliday" class="fd-alignTip" style="margin: 5px 0 6px; color: #b45309; font-weight: 600">
          今日为{{ selectedSipOption.marketHoliday }}，该境外 QDII 定投将自动顺延至 {{ selectedSipNextDate.slice(5) }}（下一个共同交易日）。
        </p>
        <p class="fd-alignTip" style="margin: 4px 0 12px; color: #64748b">
          若今日已校准过持仓请选「下一交易日」，避免今天重复加钱；遇 A股 或 港股/美股圣诞节等境外休市日都会自动顺延。
        </p>

        <label>备注 <small>选填</small><input v-model="sipForm.note" maxlength="100" placeholder="如 支付宝自动定投" /></label>
        <div v-if="sipEditing" class="line">
          <span>启用此定投计划</span>
          <van-switch v-model="sipForm.enabled" size="22px" />
        </div>

        <p v-if="modalError" class="fd-modalErr" role="alert">{{ modalError }}</p>
        <button class="primary wide" :disabled="busy">{{ busy ? '保存中…' : sipEditing ? '保存定投修改' : '开启自动定投' }}</button>
        <button v-if="sipEditing" type="button" class="fd-dangerBtn wide" :disabled="busy" @click="removeSipPlan(sipEditing)">
          <van-icon aria-hidden="true" name="delete-o" />
          <span>删除此定投计划</span>
        </button>
      </form>
    </van-popup>

    <!-- 弹窗：极简回测数据速查（摆数据，无废话） -->
    <van-popup
      :show="dataBriefOpen"
      position="bottom"
      round
      safe-area-inset-bottom
      :style="{ maxHeight: '88dvh' }"
      @click-overlay="dataBriefOpen = false"
    >
      <div class="sheet fd-briefSheet">
        <div class="sectionTitle">
          <h2>📊 回测核心数据速查</h2>
          <button type="button" class="iconBtn" aria-label="关闭" @click="dataBriefOpen = false">
            <van-icon aria-hidden="true" name="cross" />
          </button>
        </div>

        <section class="fd-briefSec">
          <div class="fd-briefHead">
            <strong>一、4 只高波科技实测（2025–2026）</strong>
            <span>¥8,000 等权 · 0 赎回费锁 + 1.5% 货基</span>
          </div>
          <p class="fd-briefSub">标的：018125 / 020973 / 012620 / 013403</p>
          <div class="fd-briefTblWrap">
            <table class="fd-briefTbl">
              <thead>
                <tr>
                  <th>纪律方案</th>
                  <th>总收益</th>
                  <th>最大回撤</th>
                  <th>夏普 / 延1天</th>
                </tr>
              </thead>
              <tbody>
                <tr class="best">
                  <td><b>深跌波段 25%</b><small>5层·买≥4%·不小卖</small></td>
                  <td class="up"><b>+31.4%</b><small>+¥2,514</small></td>
                  <td class="down">-14.2%</td>
                  <td><b>0.84</b><small>+30.4%</small></td>
                </tr>
                <tr>
                  <td><b>77 放飞版</b><small>5层·买≥3%·卖≥4%</small></td>
                  <td class="up">+21.4%<small>+¥1,712</small></td>
                  <td class="down">-14.7%</td>
                  <td>0.64<small>+18.2%</small></td>
                </tr>
                <tr>
                  <td><b>77 标准纪律</b><small>3层·买≥3%·卖≥2%</small></td>
                  <td class="up">+17.5%<small>+¥1,403</small></td>
                  <td class="down"><b>-8.5%</b></td>
                  <td>0.73<small>+19.1%</small></td>
                </tr>
                <tr>
                  <td><b>满仓死拿</b><small>10层不动</small></td>
                  <td class="up">+14.4%<small>+¥1,154</small></td>
                  <td class="down">-39.2%</td>
                  <td>0.33<small>—</small></td>
                </tr>
              </tbody>
            </table>
          </div>
          <p class="fd-briefNote">
            深跌波段单基：<b>018125 +60.4%</b> · 020973 +24.7% · 012620 +20.9% · 013403 +19.7%（全程仅卖 5 次，¥0 费）
          </p>
        </section>

        <section class="fd-briefSec">
          <div class="fd-briefHead">
            <strong>二、样本外防过拟合（2021–2026 六年）</strong>
            <span>8 只高波科技 · 392 组滚动 2 年</span>
          </div>
          <div class="fd-briefTblWrap">
            <table class="fd-briefTbl">
              <thead>
                <tr>
                  <th>纪律方案</th>
                  <th>6 年实测</th>
                  <th>2 年中位</th>
                  <th>最差 10% / 回撤</th>
                </tr>
              </thead>
              <tbody>
                <tr class="best">
                  <td><b>深跌波段 25%</b><small>5层起步</small></td>
                  <td class="up"><b>+38.1%</b></td>
                  <td class="up"><b>+19.3%</b></td>
                  <td class="down">-16.4%<small>回撤 -21.3%</small></td>
                </tr>
                <tr>
                  <td><b>77 标准纪律</b><small>3层起步</small></td>
                  <td class="up">+18.9%</td>
                  <td class="up">+9.1%</td>
                  <td class="down"><b>-1.3%</b><small>回撤 -9.9%</small></td>
                </tr>
                <tr>
                  <td><b>77 放飞版</b><small>5层起步</small></td>
                  <td class="up">+6.5%</td>
                  <td class="up">+11.5%</td>
                  <td class="down">-17.1%<small>回撤 -20.9%</small></td>
                </tr>
                <tr>
                  <td><b>满仓死拿</b><small>10层不动</small></td>
                  <td class="up">+1.3%</td>
                  <td>—</td>
                  <td class="down">-44.1%<small>6年回撤</small></td>
                </tr>
              </tbody>
            </table>
          </div>
          <div class="fd-briefPills">
            <span>2 年触发 25% 概率：<b>62%</b> vs 77标准 11%</span>
            <span>胜过 77 标准胜率：<b>68%</b></span>
            <span>3 层起步版：2 年中位 <b>+18.5%</b> / 最差 10% <b>-12.5%</b></span>
          </div>
        </section>

        <section class="fd-briefSec fd-briefRules">
          <strong>三、3 条硬边界（执行前必看）</strong>
          <ul>
            <li>
              <b>按赛道选纪律：</b>高波周期科技（机器人/软件/半导体/AI）用<b>深跌波段 25%</b>；宽基/黄金/红利用<b>77 标准</b>；长期单边下跌板块严禁硬扛（中概互联 6 年 <b>-52.9%</b>）。
            </li>
            <li>
              <b>闲钱放 1.5% 货基/短债：</b>备用仓位躺活期跑不赢余额宝，放 1.5% 货基后 38 基 6 年中位收益 <b>+5.8% → +13.3%</b>（71% 胜出）。
            </li>
            <li>
              <b>先核实 0 赎回费天数：</b>013403（恒科C）/ 018125（永赢制造C）须满 <b>30 天</b>免佣，020973 / 012620 满 <b>7 天</b>免佣。
            </li>
          </ul>
        </section>

        <div class="fd-briefFoot">
          <a class="primary compactBtn" href="./backtest/?from=app">去回测实验室自测 ↗</a>
          <button type="button" class="secondary compactBtn" @click="dataBriefOpen = false">知道了</button>
        </div>
      </div>
    </van-popup>
  </section>
</template>
