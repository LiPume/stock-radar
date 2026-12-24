import { api } from './api'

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

export interface FundQuoteInfo {
  etf_code: string
  name: string
  price: number | null
  prev_close: number | null
  change_pct: number | null
  raw_change_pct: number | null
  quote_time: string | null
  provider: string
  fetched_at: string | null
  error: string | null
  ok: boolean
}

export interface FundItemView {
  id: number
  pool_id: number
  name: string
  fund_code: string
  share_class: 'A' | 'C' | 'ETF' | 'OTHER'
  proxy_etf_code: string
  proxy_etf_name: string
  default_hold_days: number
  current_value: number
  cumulative_profit: number
  est_today_profit: number
  est_cumulative_profit: number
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
    notes: string
    enabled: boolean
  }
  metrics: {
    current_value: number
    current_layers: number
    eligible_sell_amount: number
    locked_amount: number
    cumulative_profit: number
    est_today_profit: number
    est_cumulative_profit: number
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
  is_trading_day: boolean
  market_phase?: 'PRE_OPEN' | 'TRADING' | 'CLOSED' | 'HOLIDAY'
  calendar_covered: boolean
  summary: {
    total_budget: number
    total_value: number
    total_eligible_sell: number
    total_locked: number
    total_cumulative_profit: number
    total_est_today_profit: number
    total_est_cumulative_profit: number
    action_count: number
    error_count: number
  }
  pools: FundPoolView[]
  settings: FundSettings
  status: {
    sendkey_configured: boolean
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

export const fundApi = {
  dashboard: () => api<FundDashboardData>('/funds/dashboard'),
  refresh: () => api<FundDashboardData>('/funds/refresh', 'POST'),
  sendReport: () => api<{ report: FundReportRecord; delivery: FundDeliveryRecord | null }>('/funds/report/send', 'POST'),
  testNotification: () => api<FundDeliveryRecord>('/funds/notifications/test', 'POST'),
  history: (limit = 20) => api<FundHistoryData>(`/funds/history?limit=${limit}`),
  createPool: (body: Record<string, unknown>) => api('/funds/pools', 'POST', body),
  patchPool: (id: number, body: Record<string, unknown>) => api(`/funds/pools/${id}`, 'PATCH', body),
  deletePool: (id: number) => api(`/funds/pools/${id}`, 'DELETE'),
  createItem: (body: Record<string, unknown>) => api('/funds/items', 'POST', body),
  patchItem: (id: number, body: Record<string, unknown>) => api(`/funds/items/${id}`, 'PATCH', body),
  deleteItem: (id: number) => api(`/funds/items/${id}`, 'DELETE'),
  syncItem: (id: number, body: { current_value: number; cumulative_profit: number }) =>
    api(`/funds/items/${id}/sync`, 'POST', body),
  addTx: (itemId: number, body: Record<string, unknown>) => api(`/funds/items/${itemId}/transactions`, 'POST', body),
  patchTx: (txId: number, body: Record<string, unknown>) => api(`/funds/transactions/${txId}`, 'PATCH', body),
  deleteTx: (txId: number, adjustValue = false) =>
    api(`/funds/transactions/${txId}?adjust_value=${adjustValue ? 'true' : 'false'}`, 'DELETE'),
  updateSettings: (body: FundSettings) => api<FundSettings>('/funds/settings', 'PUT', body),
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

export function providerLabel(provider: string | null | undefined): string {
  if (provider === 'hithink-fund') return '同花顺基金快照'
  if (provider === 'tencent-etf') return '腾讯 ETF 快照'
  if (provider === 'sina-etf') return '新浪 ETF 快照'
  return provider || '未拉取'
}
