// 与 API_CONTRACT.md §5 对应；金额字段为整数「分」(cents)，时间为 UTC ISO。
export type TradingDirection = 'observe' | 'hold' | 'accumulate' | 'trim' | 'sell' | 'buy' | 'avoid_default' | 'buy' | 'sell';

export interface SignalEvidence {
  id?: string;
  signal_type: 'low_percentile_reversal' | 'breakout_persistence' | 'relative_strength' | 'cross_platform_spread' | string;
  direction: TradingDirection | string;
  subject: string;
  holdings_relation: 'holding' | 'watchlist' | 'discovered' | string;
  trigger_text: string;
  metrics: Record<string, string | number | null>;
  counter_evidence: string[];
  sample_size: number;
  source_times: Record<string, string | null>;
  risks: string[];
  invalidation: string;
  next_review: string;
  rule_version: string;
  confidence: 'high' | 'medium' | 'low' | string;
  degraded: boolean;
  degrade_reasons: string[];
  as_of: string;
}

export interface PlatformQuoteUsed {
  excluded_bid_cents?: number | null;
  platform: string;
  raw_platform: string;
  sell_price_cents: number | null;
  bid_price_cents: number | null;
  sell_count: number | null;
  bid_count: number | null;
  currency: string;
  update_time: string | null;
  fetched_at: string | null;
  included_in_median: boolean;
  exclusion_reasons: string[];
}

export interface Valuation {
  market_hash_name: string;
  quantity: number;
  median_sell_price_cents: number | null;
  median_market_value_cents: number | null;
  coverage: 'none' | 'single' | 'multi' | string;
  platform_quotes: PlatformQuoteUsed[];
  steam_sell_price_cents: number | null;
  quick_sale_per_item_cents: number | null;
  quick_sale_bid_source: string | null;
  quick_sale_gross_per_item_cents: number | null;
  fee_known: boolean;
  depth_known: boolean;
  quick_sale_total_cents: number | null;
  quick_sale_known_quantity: number;
  restricted_quantity: number;
  unknown_price_quantity: number;
  quick_sale_coverage: number;
  reasons: string[];
  stale: boolean;
  as_of: string;
}

export interface HoldingItem {
  item_id: string;
  asset_id: string | null;
  market_hash_name: string;
  quantity: number;
  tradable: boolean | null;
  locked_until: string | null;
  acquired_date: string | null;
  acquired_price_cents: number | null;
  tracking_base_price_cents: number | null;
  tracking_base_at: string | null;
  local_only: boolean;
  needs_manual_match: boolean;
  notes: string | null;
  updated_at: string;
  valuation?: Valuation;
  market_value_cents?: number | null;
  pnl_cents?: number | null;
  stale?: boolean;
  error?: string | null;
  tracking_pnl_cents?: number | null;
  tracking_pct?: number | null;
}

export interface InventoryEvent {
  id?: number;
  at: string;
  event_type: string;
  item_id: string | null;
  asset_id?: string | null;
  market_hash_name: string | null;
  quantity: number | null;
  price_cents: number | null;
  details?: Record<string, unknown> | null;
}

export interface PositionSummary {
  item_id: string;
  market_hash_name: string;
  quantity: number;
  market_value_cents: number | null;
  median_sell_price_cents: number | null;
  quick_sale_total_cents: number | null;
  pnl_cents: number | null;
  cost_known: boolean;
  tradable: boolean | null;
  stale: boolean;
}

export interface Dashboard {
  demo?: boolean;
  as_of: string;
  first_run?: boolean;
  freshness: {
    quote_latest_at: string | null;
    last_sync_at: string | null;
    last_attempt_at: string | null;
    stale: boolean;
    status: 'live' | 'stale' | 'offline' | 'empty' | 'demo' | string;
  };
  holdings: {
    count: number;
    quantity: number;
    market_value_cents: number | null;
    priced_quantity: number;
    unpriced_quantity: number;
    cost_known_cents: number;
    cost_unknown_market_value_cents: number;
    cost_coverage: number;
    tracking_pnl_cents: number | null;
    tracking_base_coverage: number;
    coverage: number;
  };
  valuation: {
    valuation_source?: string;
    median: {
      value_cents: number | null;
      priced_quantity: number;
      unpriced_quantity: number;
      single_source_quantity: number;
      steam_reference_cents: number | null;
    };
    reasons: string[];
  };
  quick_sale: {
    total_cents: number | null;
    known_quantity: number;
    restricted_quantity: number;
    unpriced_quantity: number;
    coverage: number;
    fee_known: boolean;
    depth_known: boolean;
  };
  today: {
    business_date: string;
    market_change_cents: number | null;
    market_return: number | null;
    inflow_cents: number;
    outflow_cents: number;
    benchmark_return: number | null;
    excess_return: number | null;
    reasons: string[];
  };
  performance: {
    range: string;
    series: { at: string; portfolio_return: number | null; benchmark_return: number | null }[];
    gaps: boolean;
  };
  signals: SignalEvidence[];
  positions: PositionSummary[];
  index: {
    value: number | null;
    change_pct: number | null;
    as_of: string | null;
  };
  banner: string | null;
}

export interface Paged<T> {
  items: T[];
  total?: number;
  note?: string;
}

export interface ApiErrorBody {
  error?: { code?: string; message?: string; detail?: Record<string, unknown> };
}
