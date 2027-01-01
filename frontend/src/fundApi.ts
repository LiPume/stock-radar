import { api } from './api'

export interface FundUserProfile {
  id: number
  phone: string
  masked_phone: string
  nickname: string
  is_owner: boolean
  sendkey_configured: boolean
  sendkey_masked: string
}

export interface FundSessionResponse {
  access_token: string
  token_type: string
  expires_in: number
  expires_at?: string
  role: 'fund'
  user: FundUserProfile
}

export interface BuyTier {
  drop_gte: number
  add_min: number
  add_max: number
}

export interface SellTier {
  rise_gte: number
  mode: 'LAYER' | 'FRACTION'
  value: number
  label: string
}

export interface PoolRules {
  preset: string
  only_sell_eligible: boolean
  safe_guard_enabled: boolean
  profit_take_enabled: boolean
  mild_dip_layers: number
  buy_tiers: BuyTier[]
  sell_tiers: SellTier[]
}

export interface LotEligibility {
  eligible: boolean
  held_days: number
  min_hold_days: number
  eligible_sell_date: string
  days_remaining: number
}

export interface FundTx {
  id: number
  fund_item_id: number
  direction: 'BUY' | 'SELL'
  trade_date: string
  before_cutoff: boolean
  confirm_date: string
  amount: number
  remaining_amount: number
  min_hold_days: number
  note: string
  eligibility: LotEligibility | null
}

export type AssetType = 'OFF_FUND' | 'ETF' | 'A_STOCK' | 'HK_STOCK'
export type MarketSession = 'CN' | 'HK' | 'US'
export type MarketPhase = 'PRE_OPEN' | 'TRADING' | 'CLOSED' | 'HOLIDAY'
export type SipFrequency = 'DAILY' | 'WEEKLY' | 'BIWEEKLY' | 'MONTHLY'

export interface FundSipPlan {
  id: number
  fund_item_id: number
  item_name: string
  pool_name: string
  market?: MarketSession
  amount: number
  frequency: SipFrequency
  weekday: number
  day_of_month: number
  schedule_label: string
  start_date: string
  next_run_date: string
  last_run_date: string | null
  last_skip_date?: string | null
  last_skip_reason?: string
  can_undo_last?: boolean
  min_hold_days: number | null
  total_runs: number
  total_invested: number
  note: string
  enabled: boolean
}

export interface LookupAssetItem {
  asset_type: AssetType
  name: string
  fund_code: string
  proxy_etf_code: string
  proxy_etf_name: string
  share_class: 'A' | 'C' | 'ETF' | 'OTHER'
  market: MarketSession
  confirm_days: number
  default_hold_days: number
  position_ratio: number | null
  badge: string
}

export interface FundQuoteInfo {
  etf_code: string
  name: string
  price: number | null
  prev_close: number | null
  change_pct: number | null
  raw_change_pct: number | null
  quote_time: string | null
  quote_date?: string | null
  quote_kind?: 'OFFICIAL_NAV' | 'HOLDINGS_EST' | 'PROXY_EST' | 'MARKET'
  detail?: string
  provider: string
  fetched_at: string | null
  error: string | null
  ok: boolean
}

export interface FundItemView {
  id: number
  pool_id: number
  name: string
  asset_type: AssetType
  market: MarketSession
  confirm_days: number
  position_ratio: number | null
  quote_key: string
  fund_code: string
  share_class: 'A' | 'C' | 'ETF' | 'OTHER'
  proxy_etf_code: string
  proxy_etf_name: string
  default_hold_days: number
  current_value: number
  est_current_value?: number
  prev_earning_base?: number
  cumulative_profit: number
  est_today_profit: number
  est_cumulative_profit: number
  settled_date?: string | null
  settled_today?: boolean
  settled_today_profit?: number | null
  eligible_sell_amount: number
  locked_amount: number
  eligible_lots_principal: number
  locked_lots_principal: number
  next_unlock: {
    tx_id: number
    amount: number
    confirm_date: string
    min_hold_days: number
    eligible_sell_date: string
    days_remaining: number
  } | null
  special_30d_ready: { tx_id: number; amount: number; confirm_date: string }[]
  notes: string
  enabled: boolean
  synced_at: string | null
  quote: FundQuoteInfo
  transactions: FundTx[]
  sip_plans?: FundSipPlan[]
  market_holiday?: string | null
  next_sip_trading_date?: string
}

export interface FundPoolView {
  pool: {
    id: number
    slug: string
    name: string
    total_budget: number
    total_layers: number
    layer_amount: number
    max_buy_layers: number
    safe_min_layers: number
    safe_max_layers: number
    daily_target_layers: number
    profit_take_ratio: number
    profit_warn_ratio: number
    base_layers: number
    rules: PoolRules
    notes: string
    enabled: boolean
    market?: 'CN' | 'HK' | 'US' | 'MIXED'
  }
  pool_market?: 'CN' | 'HK' | 'US' | 'MIXED'
  pool_phase?: MarketPhase
  metrics: {
    current_value: number
    est_current_value?: number
    current_layers: number
    eligible_sell_amount: number
    locked_amount: number
    cumulative_profit: number
    est_today_profit: number
    est_cumulative_profit: number
    pool_change_pct?: number | null
    all_settled_today?: boolean
    profit_target: number
    profit_warn: number
    profit_progress_pct: number
    near_profit_warning: boolean
    safe_floor_amount: number
    base_amount: number
  }
  reference_quote: {
    etf_code: string
    etf_name: string
    item_name: string
    change_pct: number
    price: number
    quote_kind?: string
    detail?: string
  } | null
  decision: {
    action: string
    severity: string
    has_action: boolean
    headline: string
    detail: string
    suggested_min_amount: number
    suggested_max_amount: number
    suggested_layers_text: string
    sell_fraction: string | null
  }
  extra_notes: string[]
  items: FundItemView[]
}

export interface FundSettings {
  notifications_enabled: boolean
  report_time: string
  daily_limit: number
  discipline_notice: string
  nickname?: string
  updated_at?: string
}

export interface FundDeliveryRecord {
  id: number
  report_id: number | null
  trade_date: string
  trigger_type: string
  title: string
  body: string
  status: string
  response_code: string | null
  reason: string | null
  attempts: number
  created_at: string
}

export interface FundReportRecord {
  id: number
  trade_date: string
  trigger_type: string
  evaluated_at: string
  title: string
  body: string
  has_action: boolean
}

export interface FundDashboardData {
  as_of: string
  trade_date: string
  next_trading_date?: string
  is_trading_day: boolean
  market_phase?: MarketPhase
  hk_market_phase?: MarketPhase
  calendar_covered: boolean
  user?: FundUserProfile
  summary: {
    total_budget: number
    total_value: number
    total_est_value?: number
    total_eligible_sell: number
    total_locked: number
    total_cumulative_profit: number
    total_est_today_profit: number
    total_est_cumulative_profit: number
    all_settled_today?: boolean
    action_count: number
    error_count: number
    active_sip_count?: number
  }
  pools: FundPoolView[]
  sip_plans?: FundSipPlan[]
  settings: FundSettings
  status: {
    sendkey_configured: boolean
    sendkey_masked?: string
    hithink_configured: boolean
    scheduler_enabled: boolean
    next_report_at: string | null
    quota: { used: number; limit: number; remaining: number }
  }
  latest_report: FundReportRecord | null
  latest_delivery: FundDeliveryRecord | null
}

export interface FundHistoryData {
  reports: FundReportRecord[]
  deliveries: FundDeliveryRecord[]
}

const SESSION_KEY = 'stock_radar_fund_session_v1'

export interface StoredFundSession {
  token: string
  user?: FundUserProfile
  savedAt: string
}

export function saveFundSession(token: string, user?: FundUserProfile): void {
  try {
    const payload: StoredFundSession = { token, user, savedAt: new Date().toISOString() }
    window.localStorage.setItem(SESSION_KEY, JSON.stringify(payload))
  } catch {
    // Ignore storage quota/private-mode restrictions
  }
}

export function loadFundSession(): StoredFundSession | null {
  try {
    const raw = window.localStorage.getItem(SESSION_KEY)
    if (!raw) return null
    const parsed = JSON.parse(raw) as StoredFundSession
    if (parsed && typeof parsed.token === 'string' && parsed.token.length >= 16) {
      return parsed
    }
    return null
  } catch {
    return null
  }
}

export function clearFundSession(): void {
  try {
    window.localStorage.removeItem(SESSION_KEY)
  } catch {
    // Ignore
  }
}

export const fundApi = {
  register: (body: {
    phone: string
    password: string
    nickname?: string
    template?: '77' | 'deep_swing_25' | '77_let_run' | 'grid' | 'conservative' | 'blank'
  }) => api<FundSessionResponse>('/funds/auth/register', 'POST', body),
  login: (body: { phone: string; password: string }) => api<FundSessionResponse>('/funds/auth/login', 'POST', body),
  me: () => api<{ role: 'fund'; user: FundUserProfile }>('/funds/auth/me'),
  logout: () => api<{ logged_out: boolean }>('/funds/auth/logout', 'POST'),
  changePassword: (body: { old_password: string; new_password: string }) =>
    api('/funds/auth/change-password', 'POST', body),
  updateSendkey: (sendkey: string) => api<FundUserProfile>('/funds/sendkey', 'PUT', { sendkey }),
  presets: () => api<Record<string, PoolRules>>('/funds/presets'),
  applyPreset: (body: { preset: '77' | 'deep_swing_25' | '77_let_run' | 'grid' | 'conservative'; pool_ids?: number[] }) =>
    api<{ preset: string; updated_count: number; pool_ids: number[] }>('/funds/pools/apply-preset', 'POST', body, {
      timeoutMs: 10000,
    }),
  lookup: (q: string) => api<LookupAssetItem[]>(`/funds/lookup?q=${encodeURIComponent(q)}`),
  exportData: () => api<Record<string, unknown>>('/funds/account/export'),
  deleteAccount: (password: string) => api('/funds/account/delete', 'POST', { password }),
  dashboard: () => api<FundDashboardData>('/funds/dashboard', 'GET', undefined, { timeoutMs: 12000, retries: 1 }),
  refresh: () => api<FundDashboardData>('/funds/refresh', 'POST', undefined, { timeoutMs: 20000 }),
  sendReport: () => api<{ report: FundReportRecord; delivery: FundDeliveryRecord | null }>('/funds/report/send', 'POST'),
  testNotification: () => api<FundDeliveryRecord>('/funds/notifications/test', 'POST'),
  history: (limit = 20) => api<FundHistoryData>(`/funds/history?limit=${limit}`, 'GET', undefined, { timeoutMs: 12000, retries: 1 }),
  createPool: (body: Record<string, unknown>) =>
    api<{ id: number; dashboard?: FundDashboardData }>('/funds/pools', 'POST', body, { timeoutMs: 12000 }),
  patchPool: (id: number, body: Record<string, unknown>) =>
    api<{ id: number; dashboard?: FundDashboardData }>(`/funds/pools/${id}`, 'PATCH', body, { timeoutMs: 10000, retries: 1 }),
  deletePool: (id: number) =>
    api<{ id: number; dashboard?: FundDashboardData }>(`/funds/pools/${id}`, 'DELETE', undefined, { timeoutMs: 12000 }),
  createItem: (body: Record<string, unknown>) => api('/funds/items', 'POST', body, { timeoutMs: 12000 }),
  patchItem: (id: number, body: Record<string, unknown>) =>
    api(`/funds/items/${id}`, 'PATCH', body, { timeoutMs: 10000, retries: 1 }),
  deleteItem: (id: number) => api(`/funds/items/${id}`, 'DELETE', undefined, { timeoutMs: 12000 }),
  syncItem: (
    id: number,
    body: {
      current_value: number
      cumulative_profit: number
      today_profit?: number | null
      aligned_to_today?: boolean
      settled_date?: string
    },
  ) =>
    api<{ id: number; dashboard?: FundDashboardData }>(`/funds/items/${id}/sync`, 'POST', body, {
      timeoutMs: 10000,
      retries: 1,
    }),
  calibratePositions: (body: {
    aligned_to_today: boolean
    settled_date?: string
    items: { item_id: number; current_value: number; cumulative_profit: number; today_profit?: number | null }[]
  }) =>
    api<{ updated: number; settled_date: string; dashboard: FundDashboardData }>('/funds/positions/calibrate', 'POST', body, {
      timeoutMs: 10000,
      retries: 1,
    }),
  addTx: (itemId: number, body: Record<string, unknown>) =>
    api(`/funds/items/${itemId}/transactions`, 'POST', body, { timeoutMs: 12000 }),
  patchTx: (txId: number, body: Record<string, unknown>) =>
    api(`/funds/transactions/${txId}`, 'PATCH', body, { timeoutMs: 10000, retries: 1 }),
  deleteTx: (txId: number, adjustValue = false) =>
    api(`/funds/transactions/${txId}?adjust_value=${adjustValue ? 'true' : 'false'}`, 'DELETE', undefined, { timeoutMs: 12000 }),
  createSip: (body: {
    fund_item_id: number
    amount: number
    frequency: SipFrequency
    weekday?: number
    day_of_month?: number
    start_date?: string
    min_hold_days?: number | null
    note?: string
    enabled?: boolean
  }) => api<FundSipPlan & { dashboard?: FundDashboardData }>('/funds/sips', 'POST', body, { timeoutMs: 12000 }),
  patchSip: (id: number, body: Record<string, unknown>) =>
    api<FundSipPlan & { dashboard?: FundDashboardData }>(`/funds/sips/${id}`, 'PATCH', body, {
      timeoutMs: 10000,
      retries: 1,
    }),
  deleteSip: (id: number) =>
    api<{ id: number; dashboard?: FundDashboardData }>(`/funds/sips/${id}`, 'DELETE', undefined, { timeoutMs: 12000 }),
  skipNextSip: (id: number) =>
    api<FundSipPlan & { skipped_date: string; dashboard?: FundDashboardData }>(`/funds/sips/${id}/skip-next`, 'POST', undefined, {
      timeoutMs: 12000,
    }),
  undoLastSip: (id: number) =>
    api<FundSipPlan & { undone_date: string; undone_amount: number; dashboard?: FundDashboardData }>(
      `/funds/sips/${id}/undo-last`,
      'POST',
      undefined,
      { timeoutMs: 12000 },
    ),
  updateSettings: (body: FundSettings) =>
    api<FundSettings>('/funds/settings', 'PUT', body, { timeoutMs: 10000, retries: 1 }),
}

export function money(v: number | null | undefined): string {
  if (v == null || !Number.isFinite(v)) return '—'
  return v.toFixed(2)
}

export function signedMoney(v: number | null | undefined): string {
  if (v == null || !Number.isFinite(v)) return '—'
  return (v >= 0 ? '+' : '') + v.toFixed(2)
}

export function signedPct(v: number | null | undefined): string {
  if (v == null || !Number.isFinite(v)) return '—'
  return (v >= 0 ? '+' : '') + v.toFixed(2) + '%'
}
